"""Mock backend multi-SKU return behaviour (M0)."""
from __future__ import annotations

import unittest

from src.tools.mock_backend import MockBackend, REFERENCE_DATE


def _verify(backend: MockBackend, order_id: str, email: str) -> None:
    res = backend.lookup_order(order_id=order_id, email=email)
    assert res["ok"], res


def _label(
    backend: MockBackend,
    order_id: str,
    sku: str,
    *,
    resolution: str = "refund",
    reason: str = "change_of_mind",
    key: str,
) -> dict:
    return backend.create_return_label(
        order_id=order_id,
        sku=sku,
        resolution=resolution,
        customer_confirmed=True,
        idempotency_key=key,
        reason=reason,
        current_date=REFERENCE_DATE,
    )


def _exchange(
    backend: MockBackend,
    order_id: str,
    sku: str,
    replacement_sku: str,
    *,
    reason: str = "faulty_damaged",
    key: str,
) -> dict:
    return backend.book_exchange(
        order_id=order_id,
        sku=sku,
        replacement_sku=replacement_sku,
        customer_confirmed=True,
        idempotency_key=key,
        reason=reason,
        current_date=REFERENCE_DATE,
    )


class TestBackendMultiSku(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = MockBackend()
        self.backend.reset()

    def test_hl_10003_fixture_label_blocks_duplicate_without_return_record(self) -> None:
        _verify(self.backend, "HL-10003", "mia.thompson@example.com")
        res = _label(
            self.backend,
            "HL-10003",
            "HL-TRS-310-32-KHA",
            key="conv-test:HL-10003:HL-TRS-310-32-KHA:create_return_label",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "RETURN_ALREADY_EXISTS")

    def test_hl_10019_two_refunds_faulty_shorts(self) -> None:
        oid = "HL-10019"
        _verify(self.backend, oid, "ella.perez@example.com")
        r1 = _label(
            self.backend,
            oid,
            "HL-SHT-101-S-BLU",
            key="conv-m0:HL-10019:HL-SHT-101-S-BLU:create_return_label",
        )
        self.assertTrue(r1["ok"])
        r2 = _label(
            self.backend,
            oid,
            "HL-SHT-155-S-BLU",
            reason="faulty_damaged",
            key="conv-m0:HL-10019:HL-SHT-155-S-BLU:create_return_label",
        )
        self.assertTrue(r2["ok"])
        order = self.backend.orders[oid]
        self.assertEqual(len(self.backend.return_records), 2)
        self.assertEqual(order["refund_amount_aud"], 116.55)

    def test_hl_10019_shorts_change_of_mind_refused(self) -> None:
        oid = "HL-10019"
        _verify(self.backend, oid, "ella.perez@example.com")
        _label(
            self.backend,
            oid,
            "HL-SHT-101-S-BLU",
            key="conv-m0b:HL-10019:HL-SHT-101-S-BLU:create_return_label",
        )
        denied = _label(
            self.backend,
            oid,
            "HL-SHT-155-S-BLU",
            reason="change_of_mind",
            key="conv-m0b:HL-10019:HL-SHT-155-S-BLU:create_return_label",
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"]["code"], "INELIGIBLE")
        self.assertEqual(len(self.backend.return_records), 1)

    def test_hl_10019_refund_then_exchange_keeps_pending_refund(self) -> None:
        oid = "HL-10019"
        _verify(self.backend, oid, "ella.perez@example.com")
        _label(
            self.backend,
            oid,
            "HL-SHT-101-S-BLU",
            key="conv-m0c:HL-10019:HL-SHT-101-S-BLU:create_return_label",
        )
        ex = _exchange(
            self.backend,
            oid,
            "HL-SHT-155-S-BLU",
            "HL-SHT-155-M-BLU",
            reason="faulty_damaged",
            key="conv-m0c:HL-10019:HL-SHT-155-S-BLU:book_exchange",
        )
        self.assertTrue(ex["ok"])
        self.assertEqual(self.backend.orders[oid]["refund_status"], "pending_dropoff")

    def test_same_sku_idempotency_new_key_refused_replay_unchanged(self) -> None:
        oid = "HL-10019"
        sku = "HL-SHT-101-S-BLU"
        key1 = "conv-m0d:HL-10019:HL-SHT-101-S-BLU:create_return_label"
        key2 = "conv-m0d-alt:HL-10019:HL-SHT-101-S-BLU:create_return_label"
        _verify(self.backend, oid, "ella.perez@example.com")
        first = _label(self.backend, oid, sku, key=key1)
        self.assertTrue(first["ok"])
        dup = _label(self.backend, oid, sku, key=key2)
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["error"]["code"], "RETURN_ALREADY_EXISTS")
        replay = _label(self.backend, oid, sku, key=key1)
        self.assertTrue(replay["ok"])
        self.assertTrue(replay.get("label", {}).get("already_existed") or replay.get("idempotent_replay"))
        self.assertEqual(len(self.backend.return_records), 1)


if __name__ == "__main__":
    unittest.main()