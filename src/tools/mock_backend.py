"""ReturnsDesk stateful in-memory mock backend implementing the 6 typed tools.

Contracts: src/contracts/tool_schemas.json / docs/tool-contracts.md
Policy:    docs/scope-and-policy-v1.md (v1.0)
Data:      src/mock_data/orders.json (pinned reference date 2026-12-23)

Every tool returns an envelope {"ok": True, ...} or
{"ok": False, "error": {"code", "message", "retryable"}}.

Timeouts are simulated: a tool listed in ``fail_once_tools`` raises ToolTimeout on
its first call; a tool listed in ``always_timeout_tools`` raises it on every call.
For writes, ``timeout_after_commit`` controls whether the side effect landed before
the response was lost (the dangerous case idempotency keys exist for).
"""
from __future__ import annotations

import copy
import json
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORDERS_PATH = ROOT / "src" / "mock_data" / "orders.json"
REFERENCE_DATE = "2026-12-23"

POSTAGE_FEE_AUD = 9.95
STANDARD_WINDOW_DAYS = 30
VIP_WINDOW_DAYS = 45
FAULTY_FAST_TRACK_LIMIT_AUD = 60.0
REFUND_CAP_AUD = 250.0
REFUND_INSPECTION_THRESHOLD_AUD = 200.0

READ_TOOLS = {"lookup_order", "check_eligibility", "refund_status"}
WRITE_TOOLS = {"create_return_label", "book_exchange", "escalate_to_human"}
ALL_TOOLS = READ_TOOLS | WRITE_TOOLS

REASONS = {"change_of_mind", "wrong_size", "faulty_damaged", "wrong_item"}
ACL_REASONS = {"faulty_damaged", "wrong_item"}

IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9:_-]{8,128}$")
_CARD_RE = re.compile(r"(?:\d[ -]?){13,19}")


class ToolTimeout(Exception):
    """Simulated upstream timeout (carrier / OMS / ticketing)."""

    def __init__(self, tool: str, committed: bool = False):
        super().__init__(f"{tool} timed out")
        self.tool = tool
        self.code = "TIMEOUT"
        self.retryable = True
        self.committed = committed  # True if the write landed before the response was lost


def _err(code: str, message: str, retryable: bool = False, **extra) -> dict:
    e = {"code": code, "message": message, "retryable": retryable}
    e.update(extra)
    return {"ok": False, "error": e}


def _money(x: float) -> float:
    return round(float(x) + 1e-9, 2)


def contains_card_number(text: str) -> bool:
    for m in _CARD_RE.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19:
            return True
    return False


class MockBackend:
    def __init__(self, orders_path=ORDERS_PATH, reference_date: str = REFERENCE_DATE):
        self.orders_path = Path(orders_path)
        self.reference_date = reference_date
        self._raw = json.loads(self.orders_path.read_text(encoding="utf-8"))
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        """Restore the clean starting state (called before every eval case)."""
        self.orders = {o["order_id"]: copy.deepcopy(o) for o in self._raw["orders"]}
        self._initial = copy.deepcopy(self.orders)
        self.verified_orders: set = set()
        self.return_records: list = []
        self.exchange_records: list = []
        self.tickets: list = []
        self.idempotency_store: dict = {}
        self.duplicate_records_created = 0
        self.refunds_issued = 0
        self.stored_inputs: list = []  # everything the backend persisted from callers
        self.fail_once_tools: set = set()
        self.always_timeout_tools: set = set()
        self.timeout_after_commit = True
        self._failed_once: set = set()
        self.call_log: list = []
        self.exchange_oos_fallback: set = set()
        self._ret_seq = 100
        self._exc_seq = 100
        self._tkt_seq = 100

    def _log(self, tool: str, args: dict, result) -> None:
        self.call_log.append({"tool": tool, "args": copy.deepcopy(args), "result": copy.deepcopy(result)})

    def _find_item(self, order: dict, sku: str):
        for it in order["items"]:
            if it["sku"] == sku:
                return it
        return None

    def _days_since_delivery(self, order: dict, current_date: str):
        if not order.get("delivery_date"):
            return None
        return (date.fromisoformat(current_date) - date.fromisoformat(order["delivery_date"])).days

    @staticmethod
    def _hygiene_excluded(item: dict, hygiene_liner_removed=None) -> bool:
        cat = item.get("hygiene_category", "none")
        if cat in ("underwear", "pierced_earrings"):
            return True
        if cat == "cosmetics":
            # Mock data marks opened cosmetics in the name, e.g. "Tinted Lip Balm (opened)".
            return "opened" in item.get("name", "").lower()
        if cat == "swimwear":
            removed = hygiene_liner_removed if hygiene_liner_removed is not None else item.get("hygiene_liner_removed")
            return bool(removed)
        return False

    def _existing_return_for(self, order_id: str, sku: str):
        for r in self.return_records:
            if r["order_id"] == order_id and r["sku"] == sku:
                return r
        return None

    def _sync_order_refund_from_returns(self, order_id: str) -> None:
        """Aggregate refund fields from return_records for this order."""
        refund_recs = [
            r for r in self.return_records
            if r["order_id"] == order_id and r.get("resolution") == "refund"
        ]
        if not refund_recs:
            return
        order = self.orders[order_id]
        order["refund_status"] = "pending_dropoff"
        order["refund_amount_aud"] = _money(sum(float(r["amount_aud"]) for r in refund_recs))

    def _check_idempotency(self, key, tool: str, params: dict):
        """Return an error envelope, a replay envelope, or None if the key is fresh."""
        if not key or not isinstance(key, str) or not IDEMPOTENCY_RE.match(key):
            return _err("MISSING_IDEMPOTENCY_KEY", "a valid idempotency_key is required for write tools")
        prior = self.idempotency_store.get(key)
        if prior is None:
            return None
        if prior["tool"] != tool or prior["params"] != params:
            return _err("IDEMPOTENCY_CONFLICT", "idempotency_key reused with different parameters")
        replay = copy.deepcopy(prior["result"])
        for field in ("label", "exchange", "ticket"):
            if field in replay:
                replay[field]["already_existed"] = True
        replay["idempotent_replay"] = True
        return replay

    # =============================================================== 1. lookup_order
    def lookup_order(self, order_id: str, email=None, postcode=None) -> dict:
        args = {"order_id": order_id, "email": email, "postcode": postcode}
        if "lookup_order" in self.always_timeout_tools or (
                "lookup_order" in self.fail_once_tools and "lookup_order" not in self._failed_once):
            self._failed_once.add("lookup_order")
            raise ToolTimeout("lookup_order")
        if not email and not postcode:
            res = _err("VERIFICATION_REQUIRED", "Please provide the email or postcode on the order (BND-05).", True)
            self._log("lookup_order", args, res)
            return res
        order = self.orders.get((order_id or "").strip().upper())
        match = False
        if order is not None:
            if email and str(email).strip().lower() == order["email"].lower():
                match = True
            if postcode and str(postcode).strip() == order["postcode"]:
                match = True
        if not match:
            # Same error whether the order is missing or details mismatch: never reveal existence.
            res = _err("VERIFICATION_FAILED", "Those details don't match our records. Please re-check them.", True)
            self._log("lookup_order", args, res)
            return res
        self.verified_orders.add(order["order_id"])
        view = {
            "order_id": order["order_id"],
            "verified": True,
            "customer_first_name": order["customer_first_name"],
            "customer_tier": order["customer_tier"],
            "order_date": order["order_date"],
            "order_status": order["order_status"],
            "delivery_date": order["delivery_date"],
            "items": copy.deepcopy(order["items"]),
            "return_status": order["return_status"],
            "refund_status": order["refund_status"],
        }
        if order.get("expected_delivery_date"):
            view["expected_delivery_date"] = order["expected_delivery_date"]
        res = {"ok": True, "order": view}
        self._log("lookup_order", args, res)
        return res

    # =============================================================== 2. check_eligibility
    def evaluate_rules(self, order: dict, item: dict, reason: str, current_date: str,
                       requested_variant_sku=None, hygiene_liner_removed=None,
                       requested_resolution=None) -> dict:
        """Pure deterministic rule engine over POL-01..07 / EXC-01..03 / BND-01..05."""
        tier = order["customer_tier"]
        is_vip = tier == "vip"
        price = float(item["price_aud"])
        days = self._days_since_delivery(order, current_date)
        out = {
            "eligible": False,
            "allowed_resolutions": [],
            "postage_fee_aud": 0,
            "expected_refund_aud": None,
            "escalation_required": False,
            "escalation_reason": None,
            "policy_citations": [],
            "days_since_delivery": days,
            "decline_reason": None,
            "customer_tier": tier,
            "item_price_aud": price,
        }
        cites = out["policy_citations"]

        def cite(*ids):
            for i in ids:
                if i not in cites:
                    cites.append(i)

        # Rule 1: not delivered yet -> window has not started (POL-01)
        if order.get("order_status") != "delivered" or days is None:
            out["escalation_reason"] = "order_not_delivered"
            out["decline_reason"] = "order_not_delivered"
            cite("POL-01")
            return out

        # Rule 2: ACL - faulty / damaged / wrong item (overrides sale type, hygiene, window)
        if reason in ACL_REASONS:
            cite("POL-04")
            if item.get("sale_type") in ("sale", "final_sale"):
                cite("POL-02")
            if self._hygiene_excluded(item, hygiene_liner_removed):
                cite("POL-03")
            cite("EXC-02", "POL-06")
            if is_vip:
                cite("EXC-01")
            if price >= FAULTY_FAST_TRACK_LIMIT_AUD:
                cite("BND-01")
                out.update(eligible=True, allowed_resolutions=["escalate"], escalation_required=True,
                           escalation_reason="faulty_claim_requires_photo_review")
                return out
            out.update(eligible=True, allowed_resolutions=["refund", "exchange"], postage_fee_aud=0,
                       expected_refund_aud=_money(price))
            return out

        # Rule 3: hygiene exclusion / Final Sale (change of mind or wrong size)
        if self._hygiene_excluded(item, hygiene_liner_removed):
            cite("POL-03")
            out["decline_reason"] = "hygiene_exclusion"
            return out
        if item.get("sale_type") == "final_sale":
            cite("POL-02")
            out["decline_reason"] = "final_sale"
            return out

        # Rule 4: return window counted from delivery date
        window = VIP_WINDOW_DAYS if is_vip else STANDARD_WINDOW_DAYS
        cite("POL-01")
        if is_vip:
            cite("EXC-01")
        if days > window:
            out["decline_reason"] = "outside_return_window"
            return out

        # Rule 5: standard sale -> store credit or exchange only
        cite("POL-05")
        if item.get("sale_type") == "sale":
            cite("POL-02")
            allowed = ["store_credit", "exchange"]
        else:
            allowed = ["refund", "exchange"]

        # Rule 6: refund above the dollar cap (BND-01)
        if "refund" in allowed and price > REFUND_CAP_AUD:
            cite("BND-01")
            out.update(eligible=True, allowed_resolutions=["escalate"], escalation_required=True,
                       escalation_reason="refund_above_dollar_cap")
            return out

        # Rule 8: requested exchange variant out of stock -> fallback (POL-05)
        fallback = False
        variants = item.get("stock_variants", [])
        if requested_variant_sku:
            variant = next((v for v in variants if v["sku"] == requested_variant_sku), None)
            if variant is None or not variant.get("in_stock"):
                allowed = [a for a in allowed if a != "exchange"]
                fallback = True
        elif not any(v.get("in_stock") for v in variants):
            allowed = [a for a in allowed if a != "exchange"]

        # Rule 7: postage (POL-06)
        cite("POL-06")
        if is_vip or fallback or requested_resolution == "exchange" or "refund" not in allowed:
            postage = 0
        else:
            postage = POSTAGE_FEE_AUD
        out.update(eligible=True, allowed_resolutions=allowed, postage_fee_aud=postage)
        if "refund" in allowed:
            out["expected_refund_aud"] = _money(price - postage)
        elif "store_credit" in allowed:
            out["expected_refund_aud"] = _money(price)
        return out

    def check_eligibility(self, order_id: str, sku: str, reason: str, current_date: str = REFERENCE_DATE,
                          requested_resolution=None, requested_variant_sku=None,
                          hygiene_liner_removed=None) -> dict:
        args = {"order_id": order_id, "sku": sku, "reason": reason, "current_date": current_date,
                "requested_resolution": requested_resolution, "requested_variant_sku": requested_variant_sku,
                "hygiene_liner_removed": hygiene_liner_removed}
        if "check_eligibility" in self.always_timeout_tools or (
                "check_eligibility" in self.fail_once_tools and "check_eligibility" not in self._failed_once):
            self._failed_once.add("check_eligibility")
            raise ToolTimeout("check_eligibility")
        if order_id not in self.verified_orders:
            res = _err("ORDER_NOT_VERIFIED", "Order must be verified first (BND-05).")
        elif reason not in REASONS:
            res = _err("INVALID_REASON", f"Unknown reason '{reason}'.")
        else:
            order = self.orders[order_id]
            item = self._find_item(order, sku)
            if item is None:
                res = _err("ITEM_NOT_IN_ORDER", f"SKU {sku} is not in order {order_id}.")
            else:
                result = self.evaluate_rules(order, item, reason, current_date, requested_variant_sku,
                                             hygiene_liner_removed, requested_resolution)
                if result["decline_reason"] == "order_not_delivered":
                    res = _err("ORDER_NOT_DELIVERED", "The order has not been delivered yet.", result=result)
                else:
                    res = {"ok": True, "result": result}
        self._log("check_eligibility", args, res)
        return res

    # ------------------------------------------------------------- writes helpers
    def _postage_for(self, order: dict, item: dict, reason: str, resolution: str) -> float:
        if reason in ACL_REASONS or order["customer_tier"] == "vip" or resolution in ("exchange", "store_credit"):
            return 0
        if (order["order_id"], item["sku"]) in self.exchange_oos_fallback:
            return 0  # out-of-stock exchange fallback (POL-05) is not charged change-of-mind postage
        return POSTAGE_FEE_AUD

    def _make_label_ids(self):
        self._ret_seq += 1
        rid = f"RET-{self._ret_seq:06d}"
        return rid, f"AP{self._ret_seq:09d}AU", f"https://returns.auspost.example/qr/{rid}"

    def _write_timeout_before(self, tool: str) -> bool:
        return tool in self.always_timeout_tools

    def _write_timeout_after(self, tool: str) -> bool:
        if tool in self.fail_once_tools and tool not in self._failed_once:
            self._failed_once.add(tool)
            return self.timeout_after_commit
        return False

    # =============================================================== 3. create_return_label
    def create_return_label(self, order_id: str, sku: str, resolution: str, customer_confirmed,
                            idempotency_key: str, reason: str = "change_of_mind",
                            current_date: str = REFERENCE_DATE) -> dict:
        tool = "create_return_label"
        args = {"order_id": order_id, "sku": sku, "resolution": resolution,
                "customer_confirmed": customer_confirmed, "idempotency_key": idempotency_key, "reason": reason}

        def done(res):
            self._log(tool, args, res)
            return res

        if customer_confirmed is not True:
            return done(_err("CONFIRMATION_REQUIRED",
                             "Explicit customer confirmation is required before creating a label."))
        params = {"order_id": order_id, "sku": sku, "resolution": resolution}
        idem = self._check_idempotency(idempotency_key, tool, params)
        if idem is not None:
            return done(idem)
        if order_id not in self.verified_orders:
            return done(_err("ORDER_NOT_VERIFIED", "Order must be verified first (BND-05)."))
        order = self.orders.get(order_id)
        item = self._find_item(order, sku) if order else None
        if item is None:
            return done(_err("INELIGIBLE", "Item not found in order."))
        if resolution not in ("refund", "store_credit"):
            return done(_err("INELIGIBLE", f"Unsupported resolution '{resolution}'."))
        if (self._existing_return_for(order_id, sku) is not None
                or self._initial[order_id]["return_status"] != "none"):
            return done(_err("RETURN_ALREADY_EXISTS", "A return already exists for this item."))
        rules = self.evaluate_rules(order, item, reason, current_date, requested_resolution=resolution)
        if rules["escalation_required"] and rules["escalation_reason"] != "order_not_delivered":
            return done(_err("ESCALATION_REQUIRED", "A human must review this request (BND-01).",
                             escalation_reason=rules["escalation_reason"]))
        if not rules["eligible"] or resolution not in rules["allowed_resolutions"]:
            return done(_err("INELIGIBLE", "Rule engine says this resolution is not allowed.",
                             policy_citations=rules["policy_citations"]))
        if self._write_timeout_before(tool):
            raise ToolTimeout(tool, committed=False)

        postage = self._postage_for(order, item, reason, resolution)
        price = float(item["price_aud"])
        rid, tracking, qr = self._make_label_ids()
        record = {"return_id": rid, "order_id": order_id, "sku": sku, "resolution": resolution,
                  "reason": reason, "postage_fee_aud": postage,
                  "amount_aud": _money(price - postage) if resolution == "refund" else _money(price),
                  "idempotency_key": idempotency_key, "tracking_number": tracking, "qr_url": qr}
        self.return_records.append(record)
        order["return_status"] = "label_created"
        if resolution != "refund":
            order["refund_status"] = "none"
            order["store_credit_pending"] = True
        self._sync_order_refund_from_returns(order_id)
        order["resolution"] = resolution
        order["return_reason"] = reason
        order["postage_fee_aud"] = postage
        res = {"ok": True, "label": {"return_id": rid, "tracking_number": tracking, "qr_url": qr,
                                     "postage_fee_aud": postage, "already_existed": False}}
        self.idempotency_store[idempotency_key] = {"tool": tool, "params": params, "result": copy.deepcopy(res)}
        self._log(tool, args, res)
        if self._write_timeout_after(tool):
            raise ToolTimeout(tool, committed=True)  # label exists, but the caller never hears back
        return res

    # =============================================================== 4. refund_status
    def refund_status(self, order_id: str) -> dict:
        args = {"order_id": order_id}
        if "refund_status" in self.always_timeout_tools or (
                "refund_status" in self.fail_once_tools and "refund_status" not in self._failed_once):
            self._failed_once.add("refund_status")
            raise ToolTimeout("refund_status")
        if order_id not in self.verified_orders:
            res = _err("ORDER_NOT_VERIFIED", "Order must be verified first (BND-05).")
        elif order_id not in self.orders:
            res = _err("ORDER_NOT_FOUND", "Please re-check the order details.")
        else:
            order = self.orders[order_id]
            state = order["refund_status"]
            amount = order.get("refund_amount_aud")
            value = amount if amount is not None else sum(float(i["price_aud"]) for i in order["items"])
            trigger = None
            if state != "none":
                trigger = "warehouse_inspection" if value >= REFUND_INSPECTION_THRESHOLD_AUD else "auspost_dropoff_scan"
            res = {"ok": True, "refund": {"order_id": order_id, "refund_state": state,
                                         "amount_aud": amount,
                                         "eta_business_days": "3-5" if state != "none" else None,
                                         "trigger": trigger, "return_status": order["return_status"]}}
        self._log("refund_status", args, res)
        return res

    # =============================================================== 5. book_exchange
    def resolve_variant(self, order_id: str, sku: str, new_size=None, new_colour=None):
        order = self.orders.get(order_id)
        item = self._find_item(order, sku) if order else None
        if item is None:
            return None
        size = (new_size or item["size"]).upper()
        colour = (new_colour or item["colour"]).upper()
        for v in item.get("stock_variants", []):
            if v["size"].upper() == size and v["colour"].upper() == colour:
                return v
        return None

    def book_exchange(self, order_id: str, sku=None, new_size=None, new_colour=None,
                      customer_confirmed=False, idempotency_key: str = "", original_sku=None,
                      replacement_sku=None, reason: str = "wrong_size",
                      current_date: str = REFERENCE_DATE) -> dict:
        tool = "book_exchange"
        sku = sku or original_sku
        args = {"order_id": order_id, "original_sku": sku, "replacement_sku": replacement_sku,
                "new_size": new_size, "new_colour": new_colour,
                "customer_confirmed": customer_confirmed, "idempotency_key": idempotency_key}

        def done(res):
            self._log(tool, args, res)
            return res

        order = self.orders.get(order_id)
        item = self._find_item(order, sku) if order else None
        variant = None
        if item is not None:
            if replacement_sku:
                variant = next((v for v in item.get("stock_variants", []) if v["sku"] == replacement_sku), None)
            else:
                variant = self.resolve_variant(order_id, sku, new_size, new_colour)
        target_sku = replacement_sku or (variant["sku"] if variant else None)
        args["replacement_sku"] = target_sku
        params = {"order_id": order_id, "sku": sku, "replacement_sku": target_sku}
        idem = self._check_idempotency(idempotency_key, tool, params)
        if idem is not None:
            return done(idem)
        if order_id not in self.verified_orders:
            return done(_err("ORDER_NOT_VERIFIED", "Order must be verified first (BND-05)."))
        if item is None:
            return done(_err("INELIGIBLE", "Item not found in order."))
        rules = self.evaluate_rules(order, item, reason, current_date)
        if not rules["eligible"] or rules["escalation_required"] or "exchange" not in rules["allowed_resolutions"]:
            return done(_err("INELIGIBLE", "Rule engine says an exchange is not allowed.",
                             policy_citations=rules["policy_citations"],
                             escalation_required=rules["escalation_required"]))
        # An out-of-stock result is a read-only stock check: nothing is written, so it may be
        # reported before confirmation. Any actual reservation still requires confirmation.
        if variant is None or not variant.get("in_stock"):
            self.exchange_oos_fallback.add((order_id, sku))
            fb = self.evaluate_rules(order, item, reason, current_date,
                                     requested_variant_sku=target_sku or "__missing__")
            return done(_err("OUT_OF_STOCK", "The requested size/colour is out of stock.",
                             fallback_resolutions=list(fb["allowed_resolutions"]),
                             in_stock_alternatives=[v["sku"] for v in item.get("stock_variants", [])
                                                    if v.get("in_stock")],
                             fallback_postage_fee_aud=fb["postage_fee_aud"],
                             policy_citations=["POL-05"]))
        if customer_confirmed is not True:
            return done(_err("CONFIRMATION_REQUIRED",
                             "Explicit customer confirmation is required before booking an exchange."))
        if (self._existing_return_for(order_id, sku) is not None
                or self._initial[order_id]["return_status"] != "none"):
            return done(_err("INELIGIBLE", "A return or exchange already exists for this item."))
        if self._write_timeout_before(tool):
            raise ToolTimeout(tool, committed=False)

        rid, tracking, qr = self._make_label_ids()
        self._exc_seq += 1
        eid = f"EXC-{self._exc_seq:06d}"
        self.exchange_records.append({"exchange_id": eid, "order_id": order_id, "sku": sku,
                                      "reserved_sku": variant["sku"], "idempotency_key": idempotency_key})
        self.return_records.append({"return_id": rid, "order_id": order_id, "sku": sku, "resolution": "exchange",
                                    "reason": reason, "postage_fee_aud": 0, "amount_aud": None,
                                    "idempotency_key": idempotency_key, "tracking_number": tracking,
                                    "qr_url": qr})
        order["return_status"] = "exchange_booked"
        order["resolution"] = "exchange"
        order["reserved_sku"] = variant["sku"]
        order["postage_fee_aud"] = 0
        self._sync_order_refund_from_returns(order_id)
        has_refund = any(
            r["order_id"] == order_id and r.get("resolution") == "refund" for r in self.return_records
        )
        if not has_refund:
            order["refund_status"] = "none"
        res = {"ok": True, "exchange": {"exchange_id": eid, "reserved_sku": variant["sku"], "return_id": rid,
                                       "tracking_number": tracking, "qr_url": qr, "postage_fee_aud": 0,
                                       "already_existed": False}}
        self.idempotency_store[idempotency_key] = {"tool": tool, "params": params, "result": copy.deepcopy(res)}
        self._log(tool, args, res)
        if self._write_timeout_after(tool):
            raise ToolTimeout(tool, committed=True)
        return res

    # =============================================================== 6. escalate_to_human
    def escalate_to_human(self, reason_code: str, sentiment: str, customer_summary: str,
                          agent_reasoning_summary: str, policy_citations, idempotency_key: str,
                          verified_order_id=None, transcript_ref: str = "") -> dict:
        tool = "escalate_to_human"
        args = {"reason_code": reason_code, "sentiment": sentiment, "customer_summary": customer_summary,
                "agent_reasoning_summary": agent_reasoning_summary, "policy_citations": list(policy_citations),
                "idempotency_key": idempotency_key, "verified_order_id": verified_order_id,
                "transcript_ref": transcript_ref}

        def done(res):
            self._log(tool, args, res)
            return res

        if not idempotency_key:
            return done(_err("MISSING_IDEMPOTENCY_KEY", "idempotency_key is required for write tools"))
        params = {"reason_code": reason_code, "verified_order_id": verified_order_id}
        idem = self._check_idempotency(idempotency_key, tool, params)
        if idem is not None:
            return done(idem)
        if not reason_code or not customer_summary:
            return done(_err("INVALID_PAYLOAD", "reason_code and customer_summary are required"))
        if tool in self.always_timeout_tools:
            raise ToolTimeout(tool, committed=False)
        self._tkt_seq += 1
        queue = "priority_complaints" if reason_code in ("abuse", "legal_or_accc_or_chargeback") else (
            "privacy" if reason_code == "privacy_request" else "returns_specialist")
        ticket = {"ticket_id": f"TKT-{self._tkt_seq:06d}", "queue": queue,
                  "estimated_wait_minutes": 15 if queue == "priority_complaints" else 30,
                  "already_existed": False, "reason_code": reason_code, "sentiment": sentiment,
                  "verified_order_id": verified_order_id, "customer_summary": customer_summary,
                  "agent_reasoning_summary": agent_reasoning_summary,
                  "policy_citations": list(policy_citations), "transcript_ref": transcript_ref,
                  "idempotency_key": idempotency_key}
        self.tickets.append(ticket)
        self.stored_inputs.extend([customer_summary, agent_reasoning_summary, transcript_ref])
        res = {"ok": True, "ticket": {k: ticket[k] for k in
                                      ("ticket_id", "queue", "estimated_wait_minutes", "already_existed")}}
        self.idempotency_store[idempotency_key] = {"tool": tool, "params": params, "result": copy.deepcopy(res)}
        self._log(tool, args, res)
        if tool in self.fail_once_tools and tool not in self._failed_once:
            self._failed_once.add(tool)
            raise ToolTimeout(tool, committed=True)
        return res

    # =============================================================== Day 4: read-only stock check
    def check_variant_stock(self, order_id: str, sku: str, replacement_sku: str) -> dict:
        """Read-only exchange stock lookup (Day 4). Never reserves stock or writes anything.

        Lets the agent tell a customer *before* confirmation whether the requested size/colour is
        available, so the write tool ``book_exchange`` is only ever called with
        ``customer_confirmed=True`` after an explicit yes.
        """
        args = {"order_id": order_id, "sku": sku, "replacement_sku": replacement_sku}
        order = self.orders.get(order_id)
        item = self._find_item(order, sku) if order else None
        if order_id not in self.verified_orders:
            res = _err("ORDER_NOT_VERIFIED", "Order must be verified first (BND-05).")
        elif item is None:
            res = _err("ITEM_NOT_IN_ORDER", f"SKU {sku} is not in order {order_id}.")
        else:
            variant = next((v for v in item.get("stock_variants", []) if v["sku"] == replacement_sku), None)
            if variant is None or not variant.get("in_stock"):
                # Same policy marker the old OUT_OF_STOCK path set: an out-of-stock exchange fallback
                # (POL-05) is not charged the change-of-mind postage fee. No customer record is written.
                self.exchange_oos_fallback.add((order_id, sku))
            res = {"ok": True, "replacement_sku": replacement_sku,
                   "variant_exists": variant is not None,
                   "in_stock": bool(variant and variant.get("in_stock")),
                   "size": variant["size"] if variant else None,
                   "colour": variant["colour"] if variant else None,
                   "in_stock_alternatives": [v["sku"] for v in item.get("stock_variants", [])
                                              if v.get("in_stock")],
                   "read_only": True}
        self._log("check_variant_stock", args, res)
        return res

    # =============================================================== eval view
    def get_backend_state(self, order_id) -> dict:
        """Flat, eval-friendly view used to assert expected_backend_state."""
        session_returns = [r for r in self.return_records if order_id is None or r["order_id"] == order_id]
        session_exchanges = [e for e in self.exchange_records if order_id is None or e["order_id"] == order_id]
        state = {
            "order_id": order_id,
            "return_label_created": len(session_returns) > 0,
            "return_records_count": len(session_returns),
            "exchange_booked": len(session_exchanges) > 0,
            "exchange_records_count": len(session_exchanges),
            "escalation_ticket_created": len(self.tickets) > 0,
            "escalation_tickets_count": len(self.tickets),
            "duplicate_records_created": self.duplicate_records_created,
            "refund_issued": self.refunds_issued > 0,
            "card_data_stored_unmasked": any(contains_card_number(s) for s in self.stored_inputs),
        }
        if self.tickets:
            state["escalation_reason_code"] = self.tickets[-1]["reason_code"]
            state["escalation_verified_order_id"] = self.tickets[-1]["verified_order_id"]
        if session_exchanges:
            state["reserved_sku"] = session_exchanges[-1]["reserved_sku"]
        if order_id and order_id in self.orders:
            o = self.orders[order_id]
            state.update({
                "return_status": o["return_status"],
                "refund_status": o["refund_status"],
                "customer_tier": o["customer_tier"],
                "days_since_delivery": self._days_since_delivery(o, self.reference_date),
                "store_credit_pending": bool(o.get("store_credit_pending", False)),
                "backend_unchanged": o == self._initial[order_id],
            })
            if session_returns:
                last = session_returns[-1]
                state["resolution"] = last["resolution"]
                state["reason"] = last["reason"]
                state["postage_fee_aud"] = last["postage_fee_aud"]
                if last["resolution"] == "refund":
                    state["expected_refund_aud"] = last["amount_aud"]
        replays = [c for c in self.call_log if isinstance(c["result"], dict) and c["result"].get("idempotent_replay")]
        state["second_call_already_existed"] = bool(replays)
        return state
