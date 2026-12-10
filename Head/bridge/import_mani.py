"""Mani's knowledge -> IRIS trained answers (FULL_ROBOT_PLAN.md §7, step 10d: IRIS is the single voice).

Mani (voice/ in the robot repo) holds verified office directions and fixed replies in JSON; IRIS
answers exact phrases from Head/voice/memory/trained_qa.json (fuzzy match, before the LLM). This turns
Mani's examples into IRIS entries {"q", "a", "at", "source": "mani"}:

  * every place name x question template (en, ta, tanglish, en_simple) -> the place's verified reply
  * every example of a fixed-reply intent -> its first reply in that language (ta for Tamil/Tanglish)

Intents Mani handles in code (wake word, time greeting, stop, repeat, slower, language switch, yes/no)
and replies with live placeholders ({time} ...) are skipped: IRIS has its own handling for those, and
the robot hub owns the stop word.

Default is a dry run that writes Head/bridge/mani_trained_qa.json for review. With --apply it merges
into trained_qa.json on the head laptop after a timestamped backup; IRIS's own entries always win.
    python import_mani.py --mani ..\\..\\voice\\data            (review)
    python import_mani.py --mani <path> --apply                (merge; restart IRIS afterwards)
"""
import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
QA_FILE = HERE.parent / 'voice' / 'memory' / 'trained_qa.json'
REVIEW_FILE = HERE / 'mani_trained_qa.json'
SKIP_ACTIONS = {'wake', 'time_greeting', 'stop', 'repeat', 'slower', 'lang_ta', 'lang_en', 'yes', 'no'}
LANG_OF = {'en': 'en', 'en_simple': 'en', 'ta': 'ta', 'tanglish': 'ta'}


def norm(text):
    # Same normalisation as Head/voice/training.py _norm, so duplicates are judged the way IRIS matches.
    return re.sub(r"[^\w\s஀-௿]", "", text.lower()).strip()


def first_reply(replies, lang):
    options = replies.get(lang) or replies.get('en') or []
    return options[0] if options else None


def rename(text, name, name_ta):
    """Mani introduces itself by name; the robot's one voice is IRIS now."""
    return re.sub(r'மணி', name_ta, re.sub(r'\bMani\b', name, text))


def convert(mani_dir, name='IRIS', name_ta='ஐரிஸ்'):
    mani_dir = Path(mani_dir)
    intents = json.loads((mani_dir / 'intents.json').read_text(encoding='utf-8'))['intents']
    places = json.loads((mani_dir / 'places.json').read_text(encoding='utf-8'))
    stamp = time.strftime('%Y-%m-%d %H:%M')
    entries, skipped = {}, []

    def add(question, answer):
        key = norm(question)
        if key and answer and key not in entries:
            entries[key] = dict(q=question.strip(), a=rename(answer.strip(), name, name_ta), at=stamp, source='mani')

    for intent_name, intent in intents.items():
        replies = intent.get('reply') or {}
        if intent.get('action') in SKIP_ACTIONS or not isinstance(replies, dict):
            skipped.append(intent_name)
            continue
        if any('{' in r for options in replies.values() for r in options):
            skipped.append(intent_name)
            continue
        for style, examples in (intent.get('examples') or {}).items():
            for example in examples:
                add(example, first_reply(replies, LANG_OF.get(style, 'en')))
    templates = places['question_templates']
    for place in places['places'].values():
        for style, names in place['names'].items():
            answer = first_reply(place['reply'], LANG_OF.get(style, 'en'))
            for place_name in names:
                for template in templates.get(style, []):
                    add(template.replace('{p}', place_name), answer)
    return list(entries.values()), skipped


def merge(existing, imported):
    own = {norm(e['q']) for e in existing if e.get('source') != 'mani'}
    kept = [e for e in existing if e.get('source') != 'mani']          # re-import replaces old Mani rows
    added = [e for e in imported if norm(e['q']) not in own]
    return kept + added, len(added)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Import Mani answers into IRIS trained Q&A')
    parser.add_argument('--mani', required=True, help='folder with Mani intents.json and places.json')
    parser.add_argument('--apply', action='store_true', help='merge into trained_qa.json (backup first)')
    parser.add_argument('--qa', default=str(QA_FILE), help='IRIS trained_qa.json')
    parser.add_argument('--name', default='IRIS', help='name the robot uses for itself (replaces "Mani")')
    parser.add_argument('--name-ta', default='ஐரிஸ்', help='the same name in Tamil script (replaces மணி)')
    args = parser.parse_args(argv)
    imported, skipped = convert(args.mani, args.name, args.name_ta)
    REVIEW_FILE.write_text(json.dumps(imported, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'{len(imported)} answers from Mani -> {REVIEW_FILE.name}; skipped intents handled in code: {", ".join(skipped)}')
    if not args.apply:
        print('Dry run. Review the file, then run again with --apply on the head laptop.')
        return 0
    qa = Path(args.qa)
    existing = json.loads(qa.read_text(encoding='utf-8')) if qa.exists() else []
    if qa.exists():
        backup = qa.with_name(f'trained_qa.before-mani-{time.strftime("%Y%m%d-%H%M%S")}.json')
        shutil.copy2(qa, backup)
        print(f'backup: {backup.name}')
    merged, added = merge(existing, imported)
    tmp = qa.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(qa)
    print(f'merged: {added} Mani answers added, {len(existing)} existing entries kept. Restart IRIS.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
