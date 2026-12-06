"""Writing practice: prompt bank + a simple rule-based checker. Pure Python (no Telegram imports).

The checker is NOT a teacher: it looks at length, language/script, structure, topic keywords and
sentence shape, and then shows a model answer to compare with.
"""

import json
import logging
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "writing" / "prompts.json"

LANG_LABEL = {"hi": "हिंदी", "en": "English"}
TYPE_LABEL = {
    "essay": {"hi": "निबंध", "en": "Essay"},
    "letter": {"hi": "पत्र / प्रार्थना-पत्र", "en": "Letter / Application"},
    "paragraph": {"hi": "अनुच्छेद", "en": "Paragraph"},
    "precis": {"hi": "संक्षेपण", "en": "Precis"},
    "answer": {"hi": "उत्तर लेखन (GS)", "en": "Answer writing (GS)"},
}
TYPE_ORDER = ("answer", "essay", "letter", "paragraph", "precis")
EXAM_CODE = {"n": "nda", "s": "ssc", "b": "bank", "c": "cet", "u": "upsc"}

_EN_SALUTE = ("sir", "madam", "dear", "respected")
_EN_CLOSE = ("yours faithfully", "yours sincerely", "yours obediently", "yours lovingly", "yours truly", "yours affectionately")
_HI_SALUTE = ("महोदय", "महोदया", "प्रिय", "आदरणीय", "पूज्य", "मान्यवर")
_HI_CLOSE = ("भवदीय", "आपका", "आपकी", "तुम्हारा", "तुम्हारी", "आज्ञाकारी", "शुभचिंतक", "प्रार्थी")

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass
class Prompt:
    pid: str
    lang: str
    type: str
    title: str
    prompt: str
    min_words: int
    max_words: int
    keywords: List[str]
    points: List[str]
    model: str
    exam: str = "all"  # "all" or one exam name (e.g. "upsc")


@dataclass
class Feedback:
    score: float
    out_of: int
    words: int
    lines: List[str] = field(default_factory=list)  # one line per check, already marked ✅/⚠️/❌


class PromptBank:
    def __init__(self) -> None:
        self._prompts: List[Prompt] = []
        self.loaded = False

    def load(self, path: Optional[Path] = None) -> int:
        path = Path(path) if path else DATA_FILE
        items: List[Prompt] = []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error("Could not read writing prompts %s: %s", path, exc)
            raw = []
        for r in raw:
            try:
                items.append(
                    Prompt(
                        pid=r["id"], lang=r["lang"], type=r["type"], title=r["title"], prompt=r["prompt"],
                        min_words=int(r["min_words"]), max_words=int(r["max_words"]),
                        keywords=list(r.get("keywords", [])), points=list(r.get("points", [])), model=r["model"],
                        exam=str(r.get("exam", "all")),
                    )
                )
            except Exception as exc:
                logger.error("Bad writing prompt %s: %s", r.get("id"), exc)
        self._prompts = items
        self.loaded = True
        return len(items)

    def ensure_loaded(self) -> None:
        if not self.loaded:
            self.load()

    def all(self) -> List[Prompt]:
        self.ensure_loaded()
        return list(self._prompts)

    def index_of(self, pid: str) -> int:
        for i, p in enumerate(self.all()):
            if p.pid == pid:
                return i
        return -1

    def get(self, idx: int) -> Optional[Prompt]:
        items = self.all()
        return items[idx] if 0 <= idx < len(items) else None

    @staticmethod
    def _fits(p: Prompt, exam: str) -> bool:
        return p.exam in ("all", exam)

    def count(self, lang: str, typ: str, exam: str = "nda") -> int:
        return sum(1 for p in self.all() if p.lang == lang and p.type == typ and self._fits(p, exam))

    def types_for(self, lang: str, exam: str = "nda") -> List[str]:
        return [t for t in TYPE_ORDER if self.count(lang, t, exam)]

    def pick(self, lang: str, typ: str, rng: Optional[random.Random] = None, avoid: Optional[int] = None, exam: str = "nda") -> Optional[int]:
        rng = rng or random.Random()
        idxs = [i for i, p in enumerate(self.all()) if p.lang == lang and p.type == typ and self._fits(p, exam)]
        if len(idxs) > 1 and avoid in idxs:
            idxs.remove(avoid)
        return rng.choice(idxs) if idxs else None


prompts = PromptBank()


def count_words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def _script_ratio(text: str, lang: str) -> float:
    dev, lat = len(_DEVANAGARI.findall(text)), len(_LATIN.findall(text))
    total = dev + lat
    if not total:
        return 0.0
    return (dev if lang == "hi" else lat) / total


def evaluate(p: Prompt, text: str) -> Feedback:
    """Score a submission out of 10 using simple, explainable rules."""
    text = text.strip()
    words = count_words(text)
    score = 0.0
    lines: List[str] = []

    # 1) length (3)
    lo, hi = p.min_words, p.max_words
    if lo <= words <= hi:
        score += 3
        lines.append(f"✅ Length: {words} words (target {lo}-{hi}).")
    elif lo * 0.8 <= words <= hi * 1.2:
        score += 2
        lines.append(f"⚠️ Length: {words} words, target {lo}-{hi}. Thoda adjust karo.")
    elif lo * 0.6 <= words <= hi * 1.4:
        score += 1
        lines.append(f"⚠️ Length: {words} words, target {lo}-{hi} se kaafi door.")
    else:
        lines.append(f"❌ Length: {words} words, target {lo}-{hi}.")

    # 2) language / script (1)
    ratio = _script_ratio(text, p.lang)
    if ratio >= 0.8:
        score += 1
        lines.append(f"✅ Language: {LANG_LABEL[p.lang]} me likha hai.")
    else:
        lines.append(f"❌ Language: ye answer {LANG_LABEL[p.lang]} me hona chahiye.")

    # 3) structure (2)
    paras = [x for x in re.split(r"\n\s*\n", text) if x.strip()]
    low = text.lower()
    if p.type in ("essay", "answer"):
        if len(paras) >= 3:
            score += 2
            lines.append(f"✅ Structure: {len(paras)} paragraphs (intro, body, conclusion).")
        elif len(paras) == 2:
            score += 1
            lines.append("⚠️ Structure: 2 paragraphs. Introduction, body aur conclusion alag paragraphs me likho.")
        else:
            lines.append("❌ Structure: ek hi block hai. Khali line chhodkar 3-4 paragraphs banao.")
    elif p.type == "letter":
        salute = _EN_SALUTE if p.lang == "en" else _HI_SALUTE
        close = _EN_CLOSE if p.lang == "en" else _HI_CLOSE
        has_s = any(s in low for s in salute)
        has_c = any(c in low for c in close)
        if has_s and has_c:
            score += 2
            lines.append("✅ Format: salutation aur closing dono hain.")
        elif has_s or has_c:
            score += 1
            lines.append("⚠️ Format: " + ("closing" if has_s else "salutation") + " missing hai.")
        else:
            lines.append("❌ Format: salutation (Sir/Dear / महोदय/प्रिय) aur closing (Yours.. / भवदीय/आपका) dono likho.")
        if p.lang == "en":
            subj = "subject" in low
        else:
            subj = "विषय" in text
        if p.title.lower().find("friend") == -1 and "मित्र" not in p.title:
            lines.append("✅ Subject line hai." if subj else "⚠️ Formal letter me 'Subject / विषय:' line likhna na bhulo.")
    else:  # paragraph / precis
        if len(paras) <= 2:
            score += 2
            lines.append("✅ Structure: ek hi compact paragraph.")
        else:
            score += 1
            lines.append("⚠️ Paragraph/precis ek hi paragraph me likhna chahiye.")

    # 4) relevance (3)
    if p.keywords:
        found = [k for k in p.keywords if k.lower() in low]
        frac = len(found) / len(p.keywords)
        if frac >= 0.6:
            score += 3
            lines.append(f"✅ Topic: {len(found)}/{len(p.keywords)} key points/words cover kiye.")
        elif frac >= 0.4:
            score += 2
            lines.append(f"⚠️ Topic: {len(found)}/{len(p.keywords)} key words. Model answer ke points dekho.")
        elif frac >= 0.2:
            score += 1
            lines.append(f"⚠️ Topic: sirf {len(found)}/{len(p.keywords)} key words mile.")
        else:
            lines.append("❌ Topic: answer vishay se kam jud raha hai.")
    else:
        score += 3

    # 5) sentence shape (1)
    sents = [s for s in re.split(r"[.!?।\n]+", text) if s.strip()]
    avg = words / len(sents) if sents else 0
    ends = text.rstrip()[-1:] in ".!?।\"'”)" if text.rstrip() else False
    if sents and 5 <= avg <= 28 and ends:
        score += 1
        lines.append("✅ Sentences: lambai theek hai aur answer purn-viram par khatam hota hai.")
    else:
        lines.append("⚠️ Sentences: bahut lambe/chhote vakya ya end me full stop (। / .) nahi hai.")

    return Feedback(score=round(score, 1), out_of=10, words=words, lines=lines)
