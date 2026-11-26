"""Offline tests for scripts/generate_golden_v2.py and the review guard in eval/run.py."""

import json
from unittest.mock import MagicMock

import generate_golden_v2 as gen

GOLD = {
    "ticket_id": 1001,
    "title": "Core switch 802.1Q native VLAN mismatch causing packet drop",
    "description": "Inter-VLAN traffic is experiencing severe packet loss. Switch trunk port Gi1/0/1 reports native VLAN mismatch error.",
    "expected_kb_article_id": 1,
    "reference_resolution": "Align native VLAN across trunk ports to VLAN 999.",
}
KB_TITLE = "Core Switch VLAN Mismatch & Packet Drop Troubleshooting"
GOOD = {
    "title": "Finance team cannot reliably reach engineering shared folders",
    "description": ("Since this morning about half of our attempts to open the engineering team's shared folders "
                    "just hang and then fail. Calls between the two floors also drop. Other websites work fine. "
                    "This is blocking month-end reporting for my whole team."),
}


def test_forbidden_terms_cover_kb_title_and_technical_tokens():
    terms = gen.forbidden_terms(KB_TITLE, GOLD["title"], GOLD["description"])
    assert {"vlan", "mismatch", "switch", "packet", "troubleshooting"} <= terms
    assert "802.1q" in terms and "gi1/0/1" in terms
    assert "network" not in terms and "drop" not in terms  # everyday / symptom words stay allowed


def test_find_violations_flags_banned_terms_lengths_and_codes():
    forbidden = gen.forbidden_terms(KB_TITLE, GOLD["title"], GOLD["description"])
    original = f"{GOLD['title']} {GOLD['description']}"
    assert gen.find_violations(GOOD["title"], GOOD["description"], forbidden, original, []) == []
    issues = gen.find_violations("VLAN problem", "Packet loss on port 8021 again.", forbidden, original, [])
    text = " ".join(issues)
    assert "banned terms" in text and "title has" in text and "description has" in text and "codes" in text


def test_find_violations_rejects_near_duplicates_of_indexed_tickets():
    forbidden = set()
    dup = GOOD["title"] + " " + GOOD["description"]
    issues = gen.find_violations(GOOD["title"], GOOD["description"], forbidden, "unrelated", [dup])
    assert any("indexed ticket" in i for i in issues)


def _resp(payload):
    return MagicMock(text=json.dumps(payload))


def test_rewrite_ticket_retries_with_feedback_until_clean():
    client = MagicMock()
    bad = {"title": "Native VLAN mismatch on the core switch again", "description": GOOD["description"]}
    client.models.generate_content.side_effect = [_resp(bad), _resp(GOOD)]
    row = gen.rewrite_ticket(client, "m", GOLD, KB_TITLE, 0, [], "{feedback}{title}")
    assert row["ticket_id"] == 2001 and row["source_ticket_id"] == 1001
    assert row["expected_kb_article_id"] == 1 and row["reference_resolution"] == GOLD["reference_resolution"]
    assert row["attempts"] == 2 and row["needs_review"] is False
    second_prompt = client.models.generate_content.call_args_list[1].kwargs["contents"]
    assert second_prompt.startswith("Your previous draft broke these rules")


def test_rewrite_ticket_flags_for_review_after_max_attempts():
    client = MagicMock()
    client.models.generate_content.return_value = _resp({"title": "VLAN broken", "description": "VLAN."})
    row = gen.rewrite_ticket(client, "m", GOLD, KB_TITLE, 0, [], "{feedback}")
    assert row["needs_review"] is True and row["violations"] and row["attempts"] == gen.MAX_ATTEMPTS


def test_every_fourth_ticket_is_underspecified():
    client = MagicMock()
    client.models.generate_content.return_value = _resp(GOOD)
    kinds = [gen.rewrite_ticket(client, "m", GOLD, KB_TITLE, i, [], "{style}")["difficulty"] for i in range(8)]
    assert kinds == ["rewritten"] * 3 + ["underspecified"] + ["rewritten"] * 3 + ["underspecified"]


def test_golden_review_status(tmp_path):
    import run as eval_run

    golden = tmp_path / "golden_set_v2.jsonl"
    golden.write_text("", encoding="utf-8")
    assert eval_run.golden_review_status(golden) == "original"
    meta = tmp_path / "golden_set_v2.meta.json"
    meta.write_text(json.dumps({"reviewed": False}), encoding="utf-8")
    assert eval_run.golden_review_status(golden) == "unreviewed"
    meta.write_text(json.dumps({"reviewed": True}), encoding="utf-8")
    assert eval_run.golden_review_status(golden) == "reviewed"
