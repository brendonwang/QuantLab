import unittest
from pathlib import Path

PANEL = (
    Path(__file__).resolve().parents[1]
    / "apps"
    / "web"
    / "app"
    / "paper-trading-panel.tsx"
)


class PaperTradingPanelAccessibilityTests(unittest.TestCase):
    def test_cancel_buttons_name_the_order_they_cancel(self):
        source = PANEL.read_text(encoding="utf-8")

        self.assertEqual(source.count('aria-label={`Cancel ${order.side}'), 2)
        self.assertIn("${quantity(order.quantity)} ${order.symbol} order`}", source)


if __name__ == "__main__":
    unittest.main()
