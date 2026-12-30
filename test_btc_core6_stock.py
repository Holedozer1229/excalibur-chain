"""Stock btc_core6 (little-endian) vs flipped btc_core6f (big-endian).

Compiles both C cores and grinds the same synthetic header/target.
Stock hits must satisfy int.from_bytes(sha256d, "little") <= target
(Bitcoin convention, strict AuxPoW heights); flipped hits must satisfy
the "big" reading (legacy fork heights). Each hit is also cross-checked
against the opposite reading.
"""
import hashlib, os, re, shutil, struct, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PREV = "00" * 31 + "01"
MERKLE = "11" * 32
TIME, BITS = 1700000000, 0x207fffff
TARGET = 1 << 238  # ~18 bits of work; found in well under a second


def header(nonce):
    return (struct.pack("<I", 1) + bytes.fromhex(PREV) + bytes.fromhex(MERKLE)
            + struct.pack("<III", TIME, BITS, nonce))


def grind(binary):
    out = subprocess.run(
        [binary, PREV, MERKLE, str(TIME), "%08x" % BITS, "%064x" % TARGET,
         "1", "1", "--rot", "2731"],
        capture_output=True, text=True, timeout=120)
    m = re.search(r"FOUND (\d+) (\d+) ([0-9a-f]{64})", out.stdout)
    assert m, f"no FOUND from {binary}: rc={out.returncode} out={out.stdout!r}"
    return int(m.group(2)), m.group(3)


@unittest.skipUnless(shutil.which("gcc"), "gcc required to build C cores")
class StockCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="core6-")
        cls.binaries = {}
        for name in ("btc_core6", "btc_core6f"):
            dst = os.path.join(cls.tmp, name)
            r = subprocess.run(
                ["gcc", "-O3", "-o", dst, os.path.join(HERE, name + ".c"),
                 "-lcrypto", "-pthread"], capture_output=True, text=True)
            if r.returncode != 0:
                raise unittest.SkipTest(f"cannot build {name}: {r.stderr[-500:]}")
            cls.binaries[name] = dst

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def check(self, name, order):
        nonce, printed = grind(self.binaries[name])
        digest = hashlib.sha256(hashlib.sha256(header(nonce)).digest()).digest()
        self.assertEqual(printed, digest[::-1].hex())
        self.assertLessEqual(int.from_bytes(digest, order), TARGET,
                             f"{name} hit must satisfy {order} reading")
        opposite = "big" if order == "little" else "little"
        self.assertGreater(int.from_bytes(digest, opposite), TARGET,
                           f"{name} hit must not satisfy {opposite} reading")

    def test_stock_little_endian(self):
        self.check("btc_core6", "little")

    def test_flipped_big_endian(self):
        self.check("btc_core6f", "big")


if __name__ == "__main__":
    unittest.main()
