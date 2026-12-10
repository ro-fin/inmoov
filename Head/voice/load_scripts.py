"""Feed Thing's scripted answers (memory/thing_scripts.json) into its saved answers (memory/trained_qa.json).

Run again after editing the scripts: earlier script entries are replaced, answers taught by voice are kept.
A backup of trained_qa.json is written first. Restart Thing afterwards (Studio: Stop Thing, Start Thing).
"""
import json
import re
import shutil
import time
from pathlib import Path

MEMORY = Path(__file__).resolve().parent / "memory"
SCRIPTS, QA = MEMORY / "thing_scripts.json", MEMORY / "trained_qa.json"
SOURCE = "thing-script"
OLD_NAME = {"ஐரிஸ்": "திங்"}          # the robot was IRIS before 2026-10-29; Tamil answers still said so


def norm(text):
    return re.sub(r"[^\w\s஀-௿]", "", text.lower()).strip()


def main():
    scripts = json.loads(SCRIPTS.read_text(encoding="utf-8"))["scripts"]
    qa = json.loads(QA.read_text(encoding="utf-8"))
    backup = QA.with_name(time.strftime("trained_qa.before-scripts-%Y%m%d-%H%M%S.json"))
    shutil.copy2(QA, backup)

    renamed = 0
    for entry in qa:
        for old, new in OLD_NAME.items():
            if old in entry["a"]:
                entry["a"] = entry["a"].replace(old, new)
                renamed += 1
    kept = [e for e in qa if e.get("source") != SOURCE]
    scripted = {norm(q) for s in scripts for q in s["questions"]}
    kept = [e for e in kept if norm(e["q"]) not in scripted]       # a script replaces the same question
    stamp = time.strftime("%Y-%m-%d %H:%M")
    added = [{"q": q, "a": s["answer"], "at": stamp, "source": SOURCE} for s in scripts for q in s["questions"]]
    QA.write_text(json.dumps(kept + added, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(added)} scripted questions ({len(scripts)} answers) loaded; {len(kept)} other answers kept; "
          f"old name fixed in {renamed}; backup {backup.name}")


if __name__ == "__main__":
    main()
