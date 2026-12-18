#!/usr/bin/env python3
"""Prepare and optionally sign a Bitcoin mainnet transaction through Bitcoin Core.

Configure the local node using AETHERION_BTC_RPC_* variables. This command
never broadcasts; it returns a signed raw transaction for explicit review.
"""
import argparse

from sphinx_os.nexus.btc_mainnet_sender import BTCMainnetSender


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Prepare a Bitcoin mainnet spend (no broadcast)."
    )
    parser.add_argument("--to", required=True, help="Destination Bitcoin address")
    parser.add_argument("--amount", required=True, help="Exact BTC amount, up to 8 decimals")
    parser.add_argument(
        "--sign",
        action="store_true",
        help="sign with the configured Bitcoin Core wallet after explicit confirmation",
    )
    args = parser.parse_args(argv)

    sender = BTCMainnetSender()
    prepared = sender.create_transaction(args.to, args.amount)
    print("Network: Bitcoin mainnet")
    print(f"Destination: {prepared.address}")
    amount_whole, amount_fraction = divmod(prepared.amount_sats, 100_000_000)
    print(f"Amount: {amount_whole}.{amount_fraction:08d} BTC")
    print(f"Fee: {prepared.fee_sats} satoshis")
    print("Outputs (scriptPubKey, satoshis):")
    for script, value_sats in prepared.outputs:
        print(f"  {script}  {value_sats}")
    print(f"Unsigned PSBT: {prepared.psbt}")

    if not args.sign:
        print("Unsigned only; no signing or broadcast was performed.")
        return 0

    try:
        confirmation = input(
            "Type SIGN to sign this transaction (it will not be broadcast): "
        )
    except EOFError:
        confirmation = ""
    if confirmation.strip() != "SIGN":
        print("Signing cancelled; no transaction was signed or broadcast.")
        return 1

    signed = sender.sign_transaction(prepared)
    print(f"Signed transaction ID: {signed['txid']}")
    print(f"Signed raw transaction (not broadcast): {signed['hex']}")
    return 0


if __name__ == "__main__":
    main()
