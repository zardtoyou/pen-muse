#!/usr/bin/env python3
"""Extract the lesson bank ONLY from the book's own example lines.
After each '例' marker, the following lines are Korean example sentences
with the Chinese translation on the same line. These are verified pairs.
(Paragraph-level auto-pairing was tried and produced misaligned pairs —
dropped on purpose.)"""
import re, glob, html, json, os

SRC = os.path.expanduser("~/workspace/pen-bridge/book/src/OEBPS")
HANGUL = re.compile(r'[\uac00-\ud7a3]')
CJK = re.compile(r'[\u4e00-\u9fff]')

def lines_of(fn):
    s = open(fn, encoding='utf-8', errors='ignore').read()
    s = re.sub(r'<(br|/p|/div)[^>]*>', '\n', s)
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s)
    return [l.strip() for l in s.split('\n') if l.strip()]

def split_pair(line):
    line = re.sub(r'^\d+\s*[)）.、]\s*', '', line).strip()
    m = CJK.search(line)
    if not m:
        return None
    ko, zh = line[:m.start()].strip(), line[m.start():].strip()
    if not HANGUL.search(ko) or CJK.search(ko):
        return None
    if not (6 <= len(ko) <= 48) or len(zh) < 2:
        return None
    return ko, zh

bank, seen = [], set()
for fn in sorted(glob.glob(os.path.join(SRC, 'text*.html'))):
    lines = lines_of(fn)
    title = ""
    for l in lines[:4]:
        if HANGUL.search(l) and CJK.search(l) and len(l) < 60:
            title = re.sub(r'\s+', ' ', l)
            break
    for i, l in enumerate(lines):
        if l == '例':
            for cand in lines[i + 1:i + 4]:
                p = split_pair(cand)
                if p and p[0] not in seen:
                    seen.add(p[0])
                    bank.append({"ko": p[0], "zh": p[1], "from": title})

out = os.path.expanduser("~/workspace/pen-bridge/book/bank.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(bank, f, ensure_ascii=False, indent=1)
print("bank size:", len(bank))
for it in bank[:15]:
    print(it["ko"], "|", it["zh"][:26])
