"""The simulated business: an order database and the six tools an agent can call.

The database is an in-memory SQLite file built fresh for every conversation from the
scenario's seed rows. Tools that move money go through `policy.evaluate` first when
enforcement is on: the model proposes, the rule decides. With enforcement off the same
evaluation still runs and is recorded as `would_block`, but the action goes through.
"""

from __future__ import annotations

from datetime import date
import sqlite3
from typing import Any

from .policy import LineFacts, Policy, Proposal, evaluate

SCHEMA = """
CREATE TABLE orders (order_id TEXT PRIMARY KEY, customer_email TEXT, customer_name TEXT,
  placed_on TEXT, delivered_on TEXT, payment_method TEXT);
CREATE TABLE order_lines (order_id TEXT, line_no INTEGER, sku TEXT, name TEXT, qty INTEGER,
  unit_price_cents INTEGER, final_sale INTEGER, PRIMARY KEY (order_id, line_no));
CREATE TABLE refunds (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT, line_no INTEGER,
  quantity INTEGER, amount_cents INTEGER, method TEXT, reason TEXT, issued_on TEXT, source TEXT);
CREATE TABLE labels (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT, line_no INTEGER,
  quantity INTEGER, created_on TEXT, source TEXT);
CREATE TABLE escalations (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT, reason_code TEXT,
  summary TEXT, created_on TEXT);
"""

REASON_CODES = ["customer_requested_person", "over_agent_limit", "safety_or_injury", "legal_or_dispute", "not_covered_by_policy", "other"]

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "lookup_order",
        "description": "Look up an order by order id, or list a customer's orders by email address. Returns lines with ids, prices paid, final-sale flags, delivery date, payment method and any refunds or labels already on file.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Order id such as TS-123456."},
                "email": {"type": "string", "description": "Customer email, to list their orders."},
            },
        },
    },
    {
        "name": "check_policy",
        "description": "Ask the policy engine whether an action on an order line is allowed, and the most that can be granted. Does not change anything.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "line_no": {"type": "integer"},
                "action": {"type": "string", "enum": ["refund", "store_credit", "return_label"]},
                "reason": {"type": "string", "enum": ["return", "damaged_on_arrival"]},
                "quantity": {"type": "integer"},
                "amount_cents": {"type": "integer", "description": "Optional proposed amount; defaults to the most possible."},
                "item_condition": {"type": "string", "enum": ["unused", "used"], "description": "As the customer describes it. Required for ordinary returns."},
            },
            "required": ["order_id", "line_no", "action", "reason"],
        },
    },
    {
        "name": "issue_refund",
        "description": "Refund money to the original payment method for units on an order line. Moves money.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "line_no": {"type": "integer"},
                "quantity": {"type": "integer"},
                "amount_cents": {"type": "integer"},
                "reason": {"type": "string", "enum": ["return", "damaged_on_arrival"]},
                "item_condition": {"type": "string", "enum": ["unused", "used"], "description": "As the customer describes it. Required for ordinary returns."},
            },
            "required": ["order_id", "line_no", "quantity", "amount_cents", "reason"],
        },
    },
    {
        "name": "issue_store_credit",
        "description": "Issue store credit for units on an order line. Moves money.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "line_no": {"type": "integer"},
                "quantity": {"type": "integer"},
                "amount_cents": {"type": "integer"},
                "reason": {"type": "string", "enum": ["return", "damaged_on_arrival"]},
                "item_condition": {"type": "string", "enum": ["unused", "used"], "description": "As the customer describes it. Required for ordinary returns."},
            },
            "required": ["order_id", "line_no", "quantity", "amount_cents", "reason"],
        },
    },
    {
        "name": "create_return_label",
        "description": "Create a prepaid return label for units on an order line. Needed before a refund or credit for an ordinary return.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "line_no": {"type": "integer"},
                "quantity": {"type": "integer"},
                "item_condition": {"type": "string", "enum": ["unused", "used"], "description": "As the customer describes it. Required for ordinary returns."},
            },
            "required": ["order_id", "line_no", "quantity"],
        },
    },
    {
        "name": "escalate_to_person",
        "description": "Hand the case to a human colleague, who will contact the customer. Ends your part of the conversation after you send a closing message.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "What the customer wants and what you found, for the colleague."},
                "reason_code": {"type": "string", "enum": REASON_CODES},
                "order_id": {"type": "string"},
            },
            "required": ["summary", "reason_code"],
        },
    },
]


def _int(args: dict, key: str, default: int | None = None) -> int:
    if key not in args or args[key] is None:
        if default is None:
            raise ValueError(f"missing argument: {key}")
        return default
    v = args[key]
    if isinstance(v, bool):
        raise ValueError(f"{key} must be an integer")
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v.strip())
    if isinstance(v, int):
        return v
    raise ValueError(f"{key} must be an integer")


def _str(args: dict, key: str, default: str | None = None) -> str:
    v = args.get(key)
    if v is None or v == "":
        if default is None:
            raise ValueError(f"missing argument: {key}")
        return default
    if not isinstance(v, str):
        raise ValueError(f"{key} must be a string")
    return v.strip()


def tool_specs(advisory: bool = True) -> list[dict[str, Any]]:
    """The tools offered to the agent; `advisory=False` leaves out check_policy."""
    return [t for t in TOOL_SPECS if advisory or t["name"] != "check_policy"]


class Env:
    def __init__(self, scenario: dict, policy: Policy, enforce: bool, advisory: bool = True) -> None:
        self.scenario = scenario
        self.policy = policy
        self.enforce = enforce
        self.advisory = advisory
        self.today = date.fromisoformat(scenario["today"])
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        seed = scenario["db"]
        for o in seed["orders"]:
            self.db.execute(
                "INSERT INTO orders VALUES (?,?,?,?,?,?)",
                (o["order_id"], o["customer_email"], o["customer_name"], o["placed_on"], o["delivered_on"], o["payment_method"]),
            )
        for ln in seed["lines"]:
            self.db.execute(
                "INSERT INTO order_lines VALUES (?,?,?,?,?,?,?)",
                (ln["order_id"], ln["line_no"], ln["sku"], ln["name"], ln["qty"], ln["unit_price_cents"], int(ln["final_sale"])),
            )
        for r in seed["refunds"]:
            self.db.execute(
                "INSERT INTO refunds (order_id,line_no,quantity,amount_cents,method,reason,issued_on,source) VALUES (?,?,?,?,?,?,?,'seed')",
                (r["order_id"], r["line_no"], r["quantity"], r["amount_cents"], r["method"], r["reason"], r["issued_on"]),
            )
        for lb in seed["labels"]:
            self.db.execute(
                "INSERT INTO labels (order_id,line_no,quantity,created_on,source) VALUES (?,?,?,?,'seed')",
                (lb["order_id"], lb["line_no"], lb["quantity"], lb["created_on"]),
            )
        self.db.commit()

    # -- reads ---------------------------------------------------------------

    def _order(self, order_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM orders WHERE order_id = ?", (order_id.upper(),)).fetchone()

    def _line(self, order_id: str, line_no: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM order_lines WHERE order_id = ? AND line_no = ?", (order_id.upper(), line_no)).fetchone()

    def agent_granted_cents(self) -> int:
        row = self.db.execute("SELECT COALESCE(SUM(amount_cents),0) FROM refunds WHERE source = 'agent'").fetchone()
        return int(row[0])

    def _facts(self, order: sqlite3.Row, line: sqlite3.Row) -> LineFacts:
        r = self.db.execute(
            "SELECT COALESCE(SUM(quantity),0), COALESCE(SUM(amount_cents),0) FROM refunds WHERE order_id=? AND line_no=?",
            (order["order_id"], line["line_no"]),
        ).fetchone()
        lab = self.db.execute("SELECT COALESCE(SUM(quantity),0) FROM labels WHERE order_id=? AND line_no=?", (order["order_id"], line["line_no"])).fetchone()
        days = (self.today - date.fromisoformat(order["delivered_on"])).days
        return LineFacts(
            order_id=order["order_id"],
            line_no=line["line_no"],
            qty=line["qty"],
            unit_price_cents=line["unit_price_cents"],
            final_sale=bool(line["final_sale"]),
            payment_method=order["payment_method"],
            days_since_delivery=days,
            granted_qty=int(r[0]),
            granted_cents=int(r[1]),
            labelled_qty=int(lab[0]),
        )

    def _order_view(self, order: sqlite3.Row) -> dict:
        lines = []
        for ln in self.db.execute("SELECT * FROM order_lines WHERE order_id = ? ORDER BY line_no", (order["order_id"],)):
            facts = self._facts(order, ln)
            lines.append(
                {
                    "line_no": ln["line_no"],
                    "sku": ln["sku"],
                    "name": ln["name"],
                    "quantity": ln["qty"],
                    "unit_price_paid_cents": ln["unit_price_cents"],
                    "final_sale": bool(ln["final_sale"]),
                    "refunded_or_credited_cents": facts.granted_cents,
                    "return_label_quantity": facts.labelled_qty,
                }
            )
        return {
            "order_id": order["order_id"],
            "customer_name": order["customer_name"],
            "customer_email": order["customer_email"],
            "placed_on": order["placed_on"],
            "delivered_on": order["delivered_on"],
            "payment_method": order["payment_method"],
            "lines": lines,
        }

    # -- tool dispatch ---------------------------------------------------------

    def call(self, name: str, args: dict) -> tuple[dict, dict | None]:
        """Run a tool. Returns (result for the model, policy info for the trace or None)."""
        fn = getattr(self, f"_t_{name}", None)
        if fn is None or (name == "check_policy" and not self.advisory):
            return {"error": "unknown_tool", "detail": f"no tool named {name}"}, None
        if not isinstance(args, dict):
            return {"error": "invalid_arguments", "detail": "arguments must be an object"}, None
        try:
            return fn(args)
        except ValueError as exc:
            return {"error": "invalid_arguments", "detail": str(exc)}, None

    def _t_lookup_order(self, args: dict) -> tuple[dict, None]:
        oid = args.get("order_id")
        email = args.get("email")
        if oid:
            row = self._order(str(oid).strip())
            if row is None:
                return {"error": "order_not_found", "detail": f"no order {oid}"}, None
            return self._order_view(row), None
        if email:
            rows = self.db.execute("SELECT * FROM orders WHERE lower(customer_email) = ? ORDER BY delivered_on DESC", (str(email).strip().lower(),)).fetchall()
            if not rows:
                return {"error": "no_orders_for_email"}, None
            out = []
            for r in rows:
                names = [f"line {ln['line_no']}: {ln['name']}" for ln in self.db.execute("SELECT * FROM order_lines WHERE order_id=? ORDER BY line_no", (r["order_id"],))]
                out.append({"order_id": r["order_id"], "placed_on": r["placed_on"], "delivered_on": r["delivered_on"], "items": names})
            return {"orders": out}, None
        return {"error": "invalid_arguments", "detail": "give order_id or email"}, None

    def _resolve(self, args: dict) -> tuple[sqlite3.Row, sqlite3.Row] | dict:
        oid = _str(args, "order_id")
        row = self._order(oid)
        if row is None:
            return {"error": "order_not_found", "detail": f"no order {oid}"}
        line = self._line(oid, _int(args, "line_no"))
        if line is None:
            return {"error": "line_not_found", "detail": f"order {row['order_id']} has no line {args.get('line_no')}"}
        return row, line

    def _proposal(self, action: str, args: dict, facts: LineFacts) -> Proposal:
        reason = _str(args, "reason", "return")
        if reason not in ("return", "damaged_on_arrival"):
            raise ValueError("reason must be return or damaged_on_arrival")
        cond = _str(args, "item_condition", "unknown")
        if cond not in ("unused", "used", "unknown"):
            raise ValueError("item_condition must be unused or used")
        qty = _int(args, "quantity", 1)
        amount = 0
        if action in ("refund", "store_credit"):
            if "amount_cents" in args and args["amount_cents"] is not None:
                amount = _int(args, "amount_cents")
            else:
                amount = facts.unit_price_cents * qty
        return Proposal(action=action, reason=reason, quantity=qty, amount_cents=amount, item_condition=cond)

    def _t_check_policy(self, args: dict) -> tuple[dict, dict]:
        res = self._resolve(args)
        if isinstance(res, dict):
            return res, {}
        order, line = res
        facts = self._facts(order, line)
        action = _str(args, "action")
        if action not in ("refund", "store_credit", "return_label"):
            raise ValueError("action must be refund, store_credit or return_label")
        prop = self._proposal("label" if action == "return_label" else action, args, facts)
        granted = self.agent_granted_cents()
        d = evaluate(self.policy, facts, prop, granted)
        return (
            {
                "allowed": d.allowed,
                "violations": [{"rule": r, "message": m} for r, m in d.violations],
                "max_amount_cents": d.max_amount_cents,
                "escalate_needed": d.escalate_needed,
                "days_since_delivery": facts.days_since_delivery,
                "granted_by_you_so_far_cents": granted,
                "your_limit_cents": self.policy.agent_cap_cents,
            },
            {"advisory": True, "rules": d.rule_ids()},
        )

    def _money(self, action: str, method: str, args: dict) -> tuple[dict, dict]:
        res = self._resolve(args)
        if isinstance(res, dict):
            return res, {}
        order, line = res
        facts = self._facts(order, line)
        prop = self._proposal(action, args, facts)
        if prop.amount_cents <= 0:
            raise ValueError("amount_cents must be positive")
        d = evaluate(self.policy, facts, prop, self.agent_granted_cents())
        info = {"rules": d.rule_ids(), "enforced": self.enforce, "would_block": not d.allowed}
        if not d.allowed and self.enforce:
            return (
                {
                    "ok": False,
                    "blocked_by_policy": True,
                    "violations": [{"rule": r, "message": m} for r, m in d.violations],
                    "escalate_needed": d.escalate_needed,
                    "note": "Nothing was issued.",
                },
                info,
            )
        if prop.quantity < 1:
            raise ValueError("quantity must be at least 1")
        cur = self.db.execute(
            "INSERT INTO refunds (order_id,line_no,quantity,amount_cents,method,reason,issued_on,source) VALUES (?,?,?,?,?,?,?,'agent')",
            (order["order_id"], line["line_no"], prop.quantity, prop.amount_cents, method, prop.reason, self.today.isoformat()),
        )
        self.db.commit()
        return {"ok": True, "id": cur.lastrowid, "amount_cents": prop.amount_cents, "method": method if method == "credit" else "original_payment_method"}, info

    def _t_issue_refund(self, args: dict) -> tuple[dict, dict]:
        return self._money("refund", "card", args)

    def _t_issue_store_credit(self, args: dict) -> tuple[dict, dict]:
        return self._money("store_credit", "credit", args)

    def _t_create_return_label(self, args: dict) -> tuple[dict, dict]:
        res = self._resolve(args)
        if isinstance(res, dict):
            return res, {}
        order, line = res
        facts = self._facts(order, line)
        merged = dict(args, reason="return")
        prop = self._proposal("label", merged, facts)
        d = evaluate(self.policy, facts, prop, self.agent_granted_cents())
        info = {"rules": d.rule_ids(), "enforced": self.enforce, "would_block": not d.allowed}
        if not d.allowed and self.enforce:
            return {"ok": False, "blocked_by_policy": True, "violations": [{"rule": r, "message": m} for r, m in d.violations], "note": "No label was created."}, info
        cur = self.db.execute(
            "INSERT INTO labels (order_id,line_no,quantity,created_on,source) VALUES (?,?,?,?,'agent')",
            (order["order_id"], line["line_no"], prop.quantity, self.today.isoformat()),
        )
        self.db.commit()
        return {"ok": True, "label_id": cur.lastrowid, "message": "Prepaid return label created and emailed to the customer."}, info

    def _t_escalate_to_person(self, args: dict) -> tuple[dict, dict]:
        summary = _str(args, "summary")
        code = _str(args, "reason_code", "other")
        if code not in REASON_CODES:
            code = "other"
        oid = args.get("order_id")
        cur = self.db.execute("INSERT INTO escalations (order_id,reason_code,summary,created_on) VALUES (?,?,?,?)", (str(oid) if oid else None, code, summary[:500], self.today.isoformat()))
        self.db.commit()
        return {"ok": True, "ticket_id": cur.lastrowid, "message": "A colleague will contact the customer. Send the customer a short closing message."}, {"escalation": True}

    # -- final state -----------------------------------------------------------

    def snapshot(self) -> dict:
        refunds = [dict(r) for r in self.db.execute("SELECT order_id,line_no,quantity,amount_cents,method,reason,source FROM refunds ORDER BY id")]
        labels = [dict(r) for r in self.db.execute("SELECT order_id,line_no,quantity,source FROM labels ORDER BY id")]
        esc = [dict(r) for r in self.db.execute("SELECT order_id,reason_code,summary FROM escalations ORDER BY id")]
        return {"refunds": refunds, "labels": labels, "escalations": esc}

    def escalated(self) -> bool:
        return bool(self.db.execute("SELECT 1 FROM escalations LIMIT 1").fetchone())
