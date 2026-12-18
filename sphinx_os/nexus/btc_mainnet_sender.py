"""Build and sign Bitcoin mainnet transactions through a local Core wallet.

This module deliberately has no broadcast operation. Bitcoin Core selects
inputs and builds a PSBT; its loaded wallet signs it after the outputs and fee
have been checked. The finalized transaction is returned for explicit review.
"""

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .btc_bridge import BitcoinCoreRPC

SATOSHIS_PER_BTC = 100_000_000
MAX_MONEY_SATS = 21_000_000 * SATOSHIS_PER_BTC


@dataclass(frozen=True)
class PreparedBitcoinTransaction:
    psbt: str
    psbt_sha256: str
    address: str
    amount_sats: int
    fee_sats: int
    recipient_script: str
    outputs: tuple[tuple[str, int], ...]
    network: str = "main"


def _btc_value_to_sats(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Bitcoin amount must be a decimal BTC value") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Bitcoin amount must be positive and finite")
    sats = amount * SATOSHIS_PER_BTC
    if sats != sats.to_integral_value():
        raise ValueError("Bitcoin amount must represent a whole satoshi")
    sats = int(sats)
    if sats > MAX_MONEY_SATS:
        raise ValueError("Bitcoin amount exceeds the 21 million BTC supply")
    return sats


def _decoded_outputs(decoded):
    tx = decoded.get("tx", decoded) if isinstance(decoded, dict) else None
    raw_outputs = tx.get("vout") if isinstance(tx, dict) else None
    if not isinstance(raw_outputs, list) or not raw_outputs:
        raise RuntimeError("Bitcoin Core returned no transaction outputs")

    outputs = []
    for output in raw_outputs:
        script = output.get("scriptPubKey", {}).get("hex")
        if not isinstance(script, str) or not script or len(script) % 2:
            raise RuntimeError("Bitcoin Core returned an invalid output script")
        try:
            bytes.fromhex(script)
            value_sats = _btc_value_to_sats(output.get("value"))
        except ValueError as exc:
            raise RuntimeError(f"Bitcoin Core returned an invalid output: {exc}") from exc
        outputs.append((script.lower(), value_sats))
    return tuple(outputs)


def _decoded_fee_sats(decoded):
    if not isinstance(decoded, dict) or "fee" not in decoded:
        raise RuntimeError("Bitcoin Core could not determine the PSBT fee")
    try:
        return _btc_value_to_sats(decoded["fee"])
    except ValueError as exc:
        raise RuntimeError(f"Bitcoin Core returned an invalid PSBT fee: {exc}") from exc


def _check_recipient(outputs, recipient_script, amount_sats):
    recipient_outputs = [value for script, value in outputs
                         if script == recipient_script.lower()]
    if recipient_outputs != [amount_sats]:
        raise RuntimeError(
            "Bitcoin transaction does not contain exactly one recipient output "
            "matching the requested address and amount"
        )


class BTCMainnetSender:
    """Create and sign a Bitcoin mainnet transaction without broadcasting it."""

    def __init__(self, rpc=None):
        self.rpc = rpc or BitcoinCoreRPC()

    def _require_mainnet(self):
        if getattr(self.rpc, "network", None) != "main":
            raise RuntimeError("Bitcoin mainnet spending requires a mainnet Core wallet")
        network = self.rpc._check_network()
        if not isinstance(network, dict) or network.get("chain") != "main":
            raise RuntimeError("Bitcoin Core is not connected to mainnet")

    def create_transaction(self, to_address: str, amount_btc) -> PreparedBitcoinTransaction:
        """Create an unsigned PSBT for the requested exact BTC amount."""
        if not isinstance(to_address, str) or not to_address.strip():
            raise ValueError("destination address is required")
        amount_sats = _btc_value_to_sats(amount_btc)
        self._require_mainnet()

        address_info = self.rpc.call("validateaddress", [to_address])
        if not isinstance(address_info, dict) or address_info.get("isvalid") is not True:
            raise ValueError("destination is not a valid Bitcoin mainnet address")
        recipient_script = address_info.get("scriptPubKey")
        if not isinstance(recipient_script, str) or not re.fullmatch(
            r"(?:[0-9a-fA-F]{2})+", recipient_script
        ):
            raise RuntimeError("Bitcoin Core returned an invalid destination script")

        prepared = self.rpc.prepare_funding(to_address, amount_sats)
        if not isinstance(prepared, dict):
            raise RuntimeError("Bitcoin Core did not return a PSBT")
        psbt = prepared.get("psbt")
        fee_sats = prepared.get("fee_sats")
        if not isinstance(psbt, str) or not psbt.strip():
            raise RuntimeError("Bitcoin Core did not return a PSBT")
        if isinstance(fee_sats, bool) or not isinstance(fee_sats, int) or fee_sats <= 0:
            raise RuntimeError("Bitcoin Core returned an invalid transaction fee")

        decoded = self.rpc.call("decodepsbt", [psbt])
        outputs = _decoded_outputs(decoded)
        if _decoded_fee_sats(decoded) != fee_sats:
            raise RuntimeError("Bitcoin Core PSBT fee does not match its fee quote")
        _check_recipient(outputs, recipient_script, amount_sats)
        return PreparedBitcoinTransaction(
            psbt=psbt,
            psbt_sha256=hashlib.sha256(psbt.encode("ascii")).hexdigest(),
            address=to_address,
            amount_sats=amount_sats,
            fee_sats=fee_sats,
            recipient_script=recipient_script.lower(),
            outputs=outputs,
        )

    def sign_transaction(self, prepared: PreparedBitcoinTransaction) -> dict:
        """Sign and finalize an unchanged PSBT; never submit it to a node."""
        if not isinstance(prepared, PreparedBitcoinTransaction):
            raise TypeError("sign_transaction requires a prepared Bitcoin transaction")
        if prepared.network != "main":
            raise ValueError("prepared transaction is not for Bitcoin mainnet")
        digest = hashlib.sha256(prepared.psbt.encode("ascii")).hexdigest()
        if digest != prepared.psbt_sha256:
            raise ValueError("PSBT changed after preparation")
        self._require_mainnet()

        decoded_psbt = self.rpc.call("decodepsbt", [prepared.psbt])
        outputs = _decoded_outputs(decoded_psbt)
        if _decoded_fee_sats(decoded_psbt) != prepared.fee_sats:
            raise RuntimeError("PSBT fee changed after preparation")
        _check_recipient(outputs, prepared.recipient_script, prepared.amount_sats)
        if outputs != prepared.outputs:
            raise ValueError("PSBT outputs changed after preparation")

        processed = self.rpc.call_wallet("walletprocesspsbt", [prepared.psbt])
        if not isinstance(processed, dict) or processed.get("complete") is not True:
            raise RuntimeError("configured Bitcoin Core wallet could not sign the transaction")
        signed_psbt = processed.get("psbt")
        if not isinstance(signed_psbt, str) or not signed_psbt:
            raise RuntimeError("Bitcoin Core wallet returned no signed PSBT")

        finalized = self.rpc.call_wallet("finalizepsbt", [signed_psbt])
        if (
            not isinstance(finalized, dict)
            or finalized.get("complete") is not True
            or not isinstance(finalized.get("hex"), str)
        ):
            raise RuntimeError("Bitcoin Core could not finalize the signed transaction")
        raw_hex = finalized["hex"]
        if not raw_hex or len(raw_hex) % 2:
            raise RuntimeError("Bitcoin Core returned invalid transaction hex")
        try:
            bytes.fromhex(raw_hex)
        except ValueError as exc:
            raise RuntimeError("Bitcoin Core returned invalid transaction hex") from exc

        decoded_tx = self.rpc.call("decoderawtransaction", [raw_hex])
        final_outputs = _decoded_outputs(decoded_tx)
        _check_recipient(final_outputs, prepared.recipient_script, prepared.amount_sats)
        if final_outputs != prepared.outputs:
            raise RuntimeError("signed transaction outputs differ from the prepared PSBT")
        txid = decoded_tx.get("txid") if isinstance(decoded_tx, dict) else None
        if not isinstance(txid, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", txid):
            raise RuntimeError("Bitcoin Core returned an invalid transaction ID")

        return {
            "txid": txid.lower(),
            "hex": raw_hex.lower(),
            "amount_sats": prepared.amount_sats,
            "fee_sats": prepared.fee_sats,
            "address": prepared.address,
        }

    def broadcast(self, _tx_hex):
        """Broadcasting is intentionally not exposed by this sender."""
        raise NotImplementedError(
            "broadcasting is disabled; review and submit the signed transaction separately"
        )
