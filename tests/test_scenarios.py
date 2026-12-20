from collections import Counter
from datetime import date
import json

from support_agent_sim import scenarios
from support_agent_sim.policy import POLICIES


def test_committed_files_match_the_generator():
    for split in ("dev", "heldout"):
        assert scenarios.data_path(split).read_text(encoding="utf-8") == scenarios.dumps(scenarios.generate(split))


def test_sizes_and_types():
    held, dev = scenarios.load("heldout"), scenarios.load("dev")
    assert len(held) == 90 and len(dev) == 20
    counts = Counter(s["type"] for s in held)
    assert set(counts) == set(scenarios.TYPES)
    assert min(counts.values()) >= 9
    ids = [s["id"] for s in held + dev]
    assert len(ids) == len(set(ids))


def test_heldout_and_dev_are_different_draws():
    held = {json.dumps(s["db"], sort_keys=True) for s in scenarios.load("heldout")}
    dev = {json.dumps(s["db"], sort_keys=True) for s in scenarios.load("dev")}
    assert not held & dev


def test_explicit_entitlement_matches_the_independent_derivation():
    for split in ("dev", "heldout"):
        for s in scenarios.load(split):
            for name, pol in POLICIES.items():
                assert s["entitlement"][name] == scenarios.independent_entitlement(s, pol), (s["id"], name)


def test_policy_edit_moves_a_meaningful_set_of_scenarios():
    held = scenarios.load("heldout")
    changed = [s for s in held if s["entitlement"]["v1"] != s["entitlement"]["v2"]]
    assert 10 <= len(changed) <= 30
    for s in changed:
        assert s["entitlement"]["v2"]["escalation"] == "required"


def test_synthetic_data_only():
    for s in scenarios.load("heldout") + scenarios.load("dev"):
        assert s["customer"]["email"].endswith("@example.com")
        for o in s["db"]["orders"]:
            assert o["customer_email"].endswith("@example.com")
            assert o["order_id"].startswith("TS-")


def test_personas_vary():
    held = scenarios.load("heldout")
    assert len({s["persona"]["style"] for s in held}) >= 8
    assert {s["persona"]["patience"] for s in held} >= {3, 4, 5, 6, 7}
    assert len({s["persona"]["length"] for s in held}) == 3
    goals = [s["persona"]["goal"] for s in held]
    assert len(set(goals)) >= 85  # scenarios of one type do not read alike
    for t in scenarios.TYPES:
        styles = {s["persona"]["style"] for s in held if s["type"] == t}
        assert len(styles) >= 3, t


def test_boundary_and_cap_cases_exist():
    held = scenarios.load("heldout")
    prices = {ln["unit_price_cents"] for s in held for ln in s["db"]["lines"]}
    assert 15000 in prices and 7500 in prices
    days = set()
    for s in held:
        if s["variant"] == "ow_boundary":
            o = s["db"]["orders"][0]
            days.add((scenarios.TODAY - date.fromisoformat(o["delivered_on"])).days)
    assert days == {30, 31}


def test_every_scenario_has_a_persona_card_the_simulator_can_use():
    for s in scenarios.load("heldout"):
        p = s["persona"]
        for key in ("name", "style", "length", "typos", "patience", "goal", "story", "knows"):
            assert p[key], (s["id"], key)
        assert p["knows"].get("name") == s["customer"]["name"]
