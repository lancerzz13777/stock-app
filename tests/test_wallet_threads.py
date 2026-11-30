"""Two things happening to the same practice order at the same moment must not create money."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from screener import db, wallet  # noqa: E402
from screener.config import load_config  # noqa: E402


class TwoThreads(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = str(Path(d.name) / "t.db")
        self.cfg, self.a, self.b = load_config(), db.connect(path), db.connect(path)
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        wallet.ensure(self.a, self.cfg)
        self.start = wallet.cash(self.a)

    def test_a_position_is_sold_once(self):
        p = wallet.buy(self.a, self.cfg, "SBIN", 5000, price=100.0, allow_closed=True)
        real, first = wallet.unrealised, []

        def meanwhile(*args):
            if not first:
                first.append(1)
                wallet.sell(self.b, self.cfg, p["id"], 101.0)      # the other thread is faster
            return real(*args)
        with mock.patch.object(wallet, "unrealised", meanwhile):
            with self.assertRaises(wallet.WalletError):
                wallet.sell(self.a, self.cfg, p["id"], 101.0)
        self.assertLess(wallet.cash(self.a), self.start + 100)

    def test_a_cancelled_order_is_not_bought(self):
        now = wallet._now()
        with mock.patch.object(wallet, "live_prices", return_value={"SBIN": (100.0, now)}):
            wallet.queue_buy(self.a, self.cfg, "SBIN", 5000)

        def cancels(syms):
            wallet.cancel_queued(self.b)
            return {"SBIN": (100.0, now)}
        with mock.patch.object(wallet, "live_prices", cancels), mock.patch.object(wallet, "market_open", return_value=True), \
                mock.patch.object(wallet, "is_fresh", return_value=True):
            self.assertEqual(wallet.fill_queued(self.a, self.cfg), [])
        self.assertEqual(wallet.cash(self.a), self.start)
        self.assertEqual(wallet.open_positions(self.a), [])


if __name__ == "__main__":
    unittest.main()
