"""Plumbing test for the agent chain with a fake LLM (no API key needed).
    python tests/mock_llm_test.py
"""
import json, os, sys, re
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("GEMINI_API_KEY", "fake")
from pipeline import llm as L

calls = {"critic": 0}

def fake_text(self, system, user, temperature=None):
    if "Write the full narration" in user:
        ids = re.findall(r"\[\[(BG\d+\.\d+)\]\]", user)
        body = "\n\n".join(["You think discipline is the answer. It is not. [pause] " * 8] * 6) + "\n\n[pause]"
        return body + f"\n\n[[{ids[0]}]]\n\n[[BG99.1]]\n\nThe end lands here."
    raise AssertionError("unexpected text call")

def fake_json(self, system, user, temperature=None):
    if "Propose 10 video ideas" in user:
        return {"ideas": [{"title": f"Idea {i}", "thesis": "t", "story": "Arjuna", "concepts": ["dharma"],
                           "search_terms": ["duty", "fear", "action", "fruit"]} for i in range(3)]}
    if "Pick the ONE idea" in user:
        return {"chosen_index": 1, "reason": "r", "thumbnail_text": "PAY THE PRICE"}
    if "Write the outline" in user:
        return {"hook": "h", "movements": [], "turn": "t", "ending": "e", "final_line": "f"}
    if "harsh editor" in user:
        calls["critic"] += 1
        return {"overall": 6 if calls["critic"] == 1 else 8, "accuracy_issues": [], "cliches": ["delve"], "revision_notes": ["tighter"]}
    if "picture editor" in user:
        n = len(re.findall(r"^\d+\. \[", user, re.M))
        return {"plan": [{"paragraph": i, "keyword": "discipline" if i % 3 == 0 else None,
                          "shots": [{"source": "art", "query": "q", "stock": "s", "idea": "x"},
                                    {"source": "stock", "query": "s", "stock": "s", "idea": "y"}]} for i in range(n)]}
    if "YouTube metadata" in user:
        return {"description": "d", "chapter_labels": ["a", "b", "c", "d", "e"], "tags": ["x"]}
    raise AssertionError("unexpected json call: " + user[:80])

L.LLM.text, L.LLM.json = fake_text, fake_json
sys.argv = ["run.py", "--no-upload", "--max-seconds", "25"]
import run
run.main()
print("critic rounds:", calls["critic"])
