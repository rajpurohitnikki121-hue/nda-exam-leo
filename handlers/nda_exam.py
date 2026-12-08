"""NDA exam practice: bot sends questions one by one, marks the test at the end.

Flow:  /nda  ->  Paper (Maths / GAT / Mixed)  ->  Question count (10 / 25 / 50 / Full paper)
       ->  Negative marking ON / OFF  ->  test  ->  result (+ review of mistakes)
"""

import asyncio
import html
import logging
import time
from typing import Dict, List, Optional

from aiogram import Bot, F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from keyboards.callbacks import NavCB, NdaCB
from services import nda_engine as engine
from services import nda_seen
from services.nda_bank import NdaQuestion, bank

logger = logging.getLogger(__name__)
router = Router(name="nda_router")

LETTERS = "ABCD"
EXAM_PREFIX = {"ssc": "SSC ", "bank": "Banking ", "cet": "Rajasthan CET ", "upsc": "UPSC "}
EXTRA_EXAMS = ("ssc", "bank", "cet", "upsc")
COUNT_CHOICES = (10, 25, 50)
LANG_CODE = {"e": "en", "h": "hi"}
LANG_NAME = {"en": "🇬🇧 English medium", "hi": "🇮🇳 हिंदी माध्यम"}
LEVEL_CODE = {"e": "easy", "m": "medium", "h": "hard", "x": "x"}
LEVEL_CHAR = {v: k for k, v in LEVEL_CODE.items()}

# One active test per user. LAST keeps the finished test for "Review mistakes".
ACTIVE: Dict[int, engine.ExamSession] = {}
LAST: Dict[int, engine.ExamSession] = {}
TIMERS: Dict[int, asyncio.Task] = {}
STATS = {"started": 0, "finished": 0}  # since last restart


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _e(text: str) -> str:
    return html.escape(text, quote=False)


def _plabel(paper: str) -> str:
    return engine.paper_label(bank, paper)


def _picon(paper: str) -> str:
    if paper == "maths":
        return "📐"
    if paper == "mixed":
        return "🔀"
    exam = engine.exam_of_paper(paper)
    if exam == "ssc":
        return "📝"
    if exam == "bank":
        return "🏦"
    if exam == "cet":
        return "🏜️"
    if exam == "upsc":
        return "🇮🇳"
    return "🧠"


def _home_cb(exam: str) -> NdaCB:
    """Callback that opens the home screen of an exam."""
    return NdaCB(a={"nda": "home", "ssc": "ssc", "bank": "bnk", "cet": "cet", "upsc": "upsc"}[exam])


def _full_info(paper: str) -> str:
    if paper == "ssc":
        return "100 Q · 60 min"
    if paper == "bank":
        return "100 Q · 60 min"
    if paper == "cet":
        return "120 Q · 150 min"
    if paper == "rbi1":
        return "200 Q · 120 min"
    if paper == "rbi2":
        return "60 Q · 60 min"
    if paper in engine.SINGLE_PAPER_SUBJECT:
        subject = engine.SINGLE_PAPER_SUBJECT[paper]
        return f"{engine.FULL_COUNT[subject]} Q · {engine.FULL_MINUTES[subject]:g} min"
    if paper == "maths":
        return "120 Q · 150 min"
    if paper == "gat":
        return "150 Q · 150 min"
    return "270 Q · 300 min"


async def _edit(cb: types.CallbackQuery, text: str, kb: Optional[InlineKeyboardMarkup] = None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


def _bank_line() -> str:
    counts = bank.counts()
    line = f"📚 Question bank: Maths <b>{counts['maths']}</b> · GAT <b>{counts['gat']}</b>"
    if bank.sample_count():
        line += f"\n⚠️ <i>{bank.sample_count()} demo SAMPLE questions loaded (asli PYQ add hone baaki hain)</i>"
    return line


# --------------------------------------------------------------------------- #
# Home / paper / count / negative-marking screens
# --------------------------------------------------------------------------- #
def _home_text() -> str:
    return (
        "🎖️ <b>NDA Exam Practice</b>\n"
        "Bot khud questions bhejega, end me marks denge.\n\n"
        "📐 <b>Maths</b> — 120 Q × 2.5 = 300 marks\n"
        "🧠 <b>GAT</b> — 150 Q × 4 = 600 marks\n"
        "🔀 <b>Mixed</b> — dono papers ke questions\n\n"
        f"{_bank_line()}\n\n"
        "👇 <i>Paper choose karo:</i>"
    )


def _home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📐 Maths", callback_data=NdaCB(a="paper", v="maths").pack()))
    b.row(InlineKeyboardButton(text="🧠 GAT", callback_data=NdaCB(a="paper", v="gat").pack()))
    b.row(InlineKeyboardButton(text="🔀 Mixed (Maths + GAT)", callback_data=NdaCB(a="paper", v="mixed").pack()))
    b.row(InlineKeyboardButton(text="📚 Section-wise (Science, GK, Reasoning...)", callback_data=NdaCB(a="secs").pack()))
    b.row(InlineKeyboardButton(text="✍️ Written type (Hindi/English)", callback_data=NdaCB(a="wr", v="n").pack()))
    b.row(InlineKeyboardButton(text="📊 Marking scheme", callback_data=NdaCB(a="info").pack()))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


def _count_kb(paper: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        *[
            InlineKeyboardButton(text=f"{n} Q", callback_data=NdaCB(a="cnt", v=f"{paper}-{n}").pack())
            for n in COUNT_CHOICES
        ]
    )
    if engine.is_section_paper(paper):
        total = len(engine.section_pool(bank, paper))
        b.row(
            InlineKeyboardButton(
                text=f"📄 Saare {total} questions",
                callback_data=NdaCB(a="cnt", v=f"{paper}-0").pack(),
            )
        )
        exam = engine.exam_of_paper(paper)
        back = NdaCB(a="secs", v="" if exam == "nda" else exam)
    else:
        if paper in ("ssc", "bank", "cet", "rbi1", "rbi2"):
            name = {"ssc": "SSC", "bank": "Banking Prelims", "cet": "CET", "rbi1": "RBI Phase 1", "rbi2": "RBI Phase 2"}[paper]
            full_label = f"📄 Full test · {name} ({_full_info(paper)})"
        elif paper in engine.SINGLE_PAPER_SUBJECT:
            full_label = f"📄 Full test · section ({_full_info(paper)})"
        else:
            full_label = f"📄 Full test · NDA paper ({_full_info(paper)})"
        b.row(InlineKeyboardButton(text=full_label, callback_data=NdaCB(a="lvl", v=paper).pack()))
        back = NdaCB(a="rbi") if paper in ("rbi1", "rbi2", "rbiesi", "rbifm") else _home_cb(engine.exam_of_paper(paper))
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=back.pack()))
    return b.as_markup()


def _neg_kb(paper: str, count: int, lang: str = "e", level: str = "x") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(
            text="✅ Negative marking ON",
            callback_data=NdaCB(a="go", v=f"{paper}-{count}-1-{lang}-{level}").pack(),
        )
    )
    b.row(
        InlineKeyboardButton(
            text="🚫 Negative marking OFF",
            callback_data=NdaCB(a="go", v=f"{paper}-{count}-0-{lang}-{level}").pack(),
        )
    )
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=NdaCB(a="cnt", v=f"{paper}-{count}-{level}").pack()))
    return b.as_markup()


SCHEME_TEXT = (
    "📊 <b>NDA Marking Scheme</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "📐 <b>Maths</b>: 120 Q · sahi <b>+2.5</b> · galat <b>−0.83</b> · 300 marks · 2.5 ghante\n"
    "🧠 <b>GAT</b>: 150 Q · sahi <b>+4</b> · galat <b>−1.33</b> · 600 marks · 2.5 ghante\n"
    "   (50 English + 100 General Knowledge)\n\n"
    "• Skip kiya hua question: <b>0 marks</b>, koi penalty nahi\n"
    "• Negative marking ON/OFF test start karte waqt choose kar sakte ho\n"
    "• Custom test me time utni hi speed se milta hai jitni full paper me "
    "(Maths 1.25 min/Q, GAT 1 min/Q)"
)


SSC_SCHEME_TEXT = (
    "📊 <b>SSC Marking Scheme</b> (CGL Tier-1 pattern)\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "4 sections × 25 Q = <b>100 Q · 200 marks · 60 minute</b>\n"
    "🧩 Reasoning · 🌍 General Awareness · 📐 Quant · 📝 English\n\n"
    "• Har sahi answer: <b>+2</b>\n"
    "• Har galat answer: <b>−0.50</b> (negative marking ON ho to)\n"
    "• Skip kiya hua question: <b>0 marks</b>\n"
    "• Custom test me time utni hi speed se milta hai (36 second/question)"
)


def _ssc_home_text() -> str:
    counts = bank.counts()
    return (
        "📝 <b>SSC Exam Practice</b>\n"
        "Bot khud questions bhejega, end me marks denge.\n\n"
        "🧩 <b>Reasoning</b> · 🌍 <b>General Awareness</b> · 📐 <b>Quant (Maths)</b> · 📝 <b>English</b>\n"
        "Full paper: 100 Q × 2 = 200 marks · 60 min · negative −0.50\n\n"
        f"📚 Question bank: Reasoning <b>{counts['ssc_reasoning']}</b> · GA <b>{counts['ssc_gs']}</b> · "
        f"Quant <b>{counts['ssc_quant']}</b> · English <b>{counts['ssc_english']}</b>\n"
        "⚠️ <i>Ye original practice questions hain, asli SSC PYQ nahi.</i>\n\n"
        "👇 <i>Paper choose karo:</i>"
    )


def _ssc_home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎯 Full Mixed (all 4 sections)", callback_data=NdaCB(a="paper", v="ssc").pack()))
    b.row(
        InlineKeyboardButton(text="🧩 Reasoning", callback_data=NdaCB(a="paper", v="sscreasoning").pack()),
        InlineKeyboardButton(text="🌍 General Awareness", callback_data=NdaCB(a="paper", v="sscgs").pack()),
    )
    b.row(
        InlineKeyboardButton(text="📐 Quant", callback_data=NdaCB(a="paper", v="sscquant").pack()),
        InlineKeyboardButton(text="📝 English", callback_data=NdaCB(a="paper", v="sscenglish").pack()),
    )
    b.row(InlineKeyboardButton(text="📚 Topic-wise", callback_data=NdaCB(a="secs", v="ssc").pack()))
    b.row(InlineKeyboardButton(text="✍️ Written type (Hindi/English)", callback_data=NdaCB(a="wr", v="s").pack()))
    b.row(InlineKeyboardButton(text="📊 Marking scheme", callback_data=NdaCB(a="info", v="ssc").pack()))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


@router.message(Command("ssc"))
async def cmd_ssc(message: types.Message) -> None:
    bank.ensure_loaded()
    await message.answer(_ssc_home_text(), reply_markup=_ssc_home_kb())


@router.callback_query(NdaCB.filter(F.a == "ssc"))
async def cb_ssc_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, _ssc_home_text(), _ssc_home_kb())
    await cb.answer()


BANK_SCHEME_TEXT = (
    "📊 <b>Banking Marking Scheme</b> (IBPS / SBI Prelims style)\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "📝 English 30 Q · 📐 Quant 35 Q · 🧩 Reasoning 35 Q\n"
    "= <b>100 Q · 100 marks · 60 minute</b> (har section 20 min)\n\n"
    "• Har sahi answer: <b>+1</b>\n"
    "• Har galat answer: <b>−0.25</b> (negative marking ON ho to)\n"
    "• Skip kiya hua question: <b>0 marks</b>\n"
    "• 🏦 Banking &amp; General Awareness alag practice section hai (Mains style: 50 Q · 35 min)\n"
    "• Custom test me time utni hi speed se milta hai"
)


def _bank_home_text() -> str:
    counts = bank.counts()
    return (
        "🏦 <b>Banking Exam Practice</b>\n"
        "IBPS / SBI / RRB style. Bot khud questions bhejega, end me marks denge.\n\n"
        "Prelims: English 30 + Quant 35 + Reasoning 35 = 100 Q · 60 min · negative −0.25\n"
        "Plus: 🏦 Banking &amp; General Awareness\n\n"
        f"📚 Question bank: English <b>{counts['bank_english']}</b> · Quant <b>{counts['bank_quant']}</b> · "
        f"Reasoning <b>{counts['bank_reasoning']}</b> · Banking GA <b>{counts['bank_ga']}</b>\n"
        "⚠️ <i>Ye original practice questions hain, asli PYQ nahi.</i>\n\n"
        "👇 <i>Paper choose karo:</i>"
    )


def _bank_home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎯 Full Prelims (100 Q · 60 min)", callback_data=NdaCB(a="paper", v="bank").pack()))
    b.row(
        InlineKeyboardButton(text="📝 English", callback_data=NdaCB(a="paper", v="bankenglish").pack()),
        InlineKeyboardButton(text="📐 Quant", callback_data=NdaCB(a="paper", v="bankquant").pack()),
    )
    b.row(
        InlineKeyboardButton(text="🧩 Reasoning", callback_data=NdaCB(a="paper", v="bankreasoning").pack()),
        InlineKeyboardButton(text="🏦 Banking & GA", callback_data=NdaCB(a="paper", v="bankga").pack()),
    )
    b.row(InlineKeyboardButton(text="🏛️ RBI Grade B (Phase 1 + Phase 2)", callback_data=NdaCB(a="rbi").pack()))
    b.row(InlineKeyboardButton(text="📚 Topic-wise", callback_data=NdaCB(a="secs", v="bank").pack()))
    b.row(InlineKeyboardButton(text="✍️ Written type (Hindi/English)", callback_data=NdaCB(a="wr", v="b").pack()))
    b.row(InlineKeyboardButton(text="📊 Marking scheme", callback_data=NdaCB(a="info", v="bank").pack()))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


@router.message(Command("bank"))
async def cmd_bank_exam(message: types.Message) -> None:
    bank.ensure_loaded()
    await message.answer(_bank_home_text(), reply_markup=_bank_home_kb())


@router.callback_query(NdaCB.filter(F.a == "bnk"))
async def cb_bank_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, _bank_home_text(), _bank_home_kb())
    await cb.answer()


RBI_TEXT = (
    "🏛️ <b>RBI Grade B (Officers) Practice</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "<b>Phase 1</b> (qualifying, objective): Reasoning 60 + General Awareness 80 + English 30 + Quant 30 = "
    "<b>200 Q · 120 min</b> · galat answer pe −0.25.\n\n"
    "<b>Phase 2</b> (300 marks, 3 papers):\n"
    "• Paper I – Economic &amp; Social Issues: 30 objective Q (50 marks, 30 min) + descriptive (50 marks)\n"
    "• Paper II – English Writing Skills: descriptive (100 marks)\n"
    "• Paper III – Finance &amp; Management: 30 objective Q (50 marks, 30 min) + descriptive (50 marks)\n"
    "Bot me Phase 2 ke objective parts (ESI + F&amp;M) test hote hain; descriptive/writing ke liye "
    "<b>✍️ Written type</b> use karo. Negative marking 1/4.\n\n"
    "<i>⚠️ Pattern coaching/portal sources se liya hai, official RBI notification se zaroor verify kar lo. "
    "Questions original practice hain, asli PYQ nahi. RBI ke ESI/F&amp;M questions abhi sirf English me hain.</i>"
)


def _rbi_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎯 Phase 1 · Full test (200 Q · 120 min)", callback_data=NdaCB(a="paper", v="rbi1").pack()))
    b.row(InlineKeyboardButton(text="🎯 Phase 2 · Objective (ESI + F&M, 60 Q)", callback_data=NdaCB(a="paper", v="rbi2").pack()))
    b.row(
        InlineKeyboardButton(text="📈 Phase 2 · ESI", callback_data=NdaCB(a="paper", v="rbiesi").pack()),
        InlineKeyboardButton(text="💼 Phase 2 · F&M", callback_data=NdaCB(a="paper", v="rbifm").pack()),
    )
    b.row(InlineKeyboardButton(text="✍️ Written type (Phase 2 descriptive)", callback_data=NdaCB(a="wr", v="b").pack()))
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=NdaCB(a="bnk").pack()))
    return b.as_markup()


@router.callback_query(NdaCB.filter(F.a == "rbi"))
async def cb_rbi_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, RBI_TEXT, _rbi_kb())
    await cb.answer()


CET_SCHEME_TEXT = (
    "📊 <b>Rajasthan CET (12th / Senior Secondary level)</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "<b>120 Q · 240 marks · 2.5 ghante</b> (har question 2 marks)\n\n"
    "• Har sahi answer: <b>+2</b>\n"
    "• Har galat answer: <b>−0.67</b> (1/3 negative marking, ON ho to)\n"
    "• Skip kiya hua question: <b>0 marks</b>\n\n"
    "Syllabus: Rajasthan GK (history, art &amp; culture, geography, polity, economy), General Science, "
    "Maths + Reasoning, Hindi + English, Computer, Current Affairs.\n\n"
    "<i>Board section-wise questions fix nahi karta. Bot me ye indicative split hai: Rajasthan GK 58, "
    "GK &amp; Science 20, Reasoning &amp; Maths 19, Hindi &amp; English 17, Computer 6. "
    "Negative marking ka exact rule (2/3 ya 1/3 mark) official RSSB notice se confirm kar lo. "
    "Current Affairs abhi bank me nahi hain.</i>"
)


def _cet_home_text() -> str:
    counts = bank.counts()
    return (
        "🏜️ <b>Rajasthan CET Practice (12th level)</b>\n"
        "Bot khud questions bhejega, end me marks denge.\n\n"
        "Full paper: 120 Q × 2 = 240 marks · 2.5 ghante · negative 1/3\n\n"
        f"📚 Question bank: GK <b>{counts['cet_gk']}</b> · Rajasthan GK <b>{counts['cet_raj']}</b> · "
        f"Hindi+English <b>{counts['cet_lang']}</b> · Reasoning+Maths <b>{counts['cet_reasoning']}</b> · "
        f"Computer <b>{counts['cet_computer']}</b>\n"
        "⚠️ <i>Ye original practice questions hain, asli CET PYQ nahi.</i>\n\n"
        "👇 <i>Paper choose karo:</i>"
    )


def _cet_home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🎯 Full CET (120 Q · 2.5 hr)", callback_data=NdaCB(a="paper", v="cet").pack()))
    b.row(InlineKeyboardButton(text="🏜️ Rajasthan GK", callback_data=NdaCB(a="paper", v="cetraj").pack()))
    b.row(
        InlineKeyboardButton(text="🌍 GK & Science", callback_data=NdaCB(a="paper", v="cetgk").pack()),
        InlineKeyboardButton(text="📝 Hindi & English", callback_data=NdaCB(a="paper", v="cetlang").pack()),
    )
    b.row(
        InlineKeyboardButton(text="🧩 Reasoning & Maths", callback_data=NdaCB(a="paper", v="cetreasoning").pack()),
        InlineKeyboardButton(text="💻 Computer", callback_data=NdaCB(a="paper", v="cetcomputer").pack()),
    )
    b.row(InlineKeyboardButton(text="📚 Topic-wise", callback_data=NdaCB(a="secs", v="cet").pack()))
    b.row(InlineKeyboardButton(text="✍️ Written type (Hindi/English)", callback_data=NdaCB(a="wr", v="c").pack()))
    b.row(InlineKeyboardButton(text="📊 Marking scheme", callback_data=NdaCB(a="info", v="cet").pack()))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


UPSC_SCHEME_TEXT = (
    "📊 <b>UPSC Civil Services Prelims</b>\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "<b>GS Paper I:</b> 100 Q · 200 marks · 2 ghante (har sahi +2, galat −0.67)\n"
    "<b>CSAT Paper II:</b> 80 Q · 200 marks · 2 ghante (har sahi +2.5, galat −0.83)\n"
    "• Skip kiya hua question: <b>0 marks</b>\n\n"
    "Bot me GS questions NCERT (6th–12th) ke concepts par based hain: History, Geography, Polity, "
    "Economy, Environment, Science. CSAT me quant, reasoning aur data-based questions hain.\n\n"
    "<i>Real CSAT sirf qualifying (33%) hota hai. Reading comprehension passages abhi bank me nahi hain. "
    "Ye original practice questions hain, asli UPSC PYQ nahi.</i>"
)


def _upsc_home_text() -> str:
    counts = bank.counts()
    return (
        "🇮🇳 <b>UPSC Prelims Practice (NCERT based)</b>\n"
        "Bot khud questions bhejega, end me marks denge.\n\n"
        "GS: 100 Q × 2 · CSAT: 80 Q × 2.5 · 2 ghante each · negative 1/3\n\n"
        f"📚 Question bank: GS <b>{counts['upsc_gs']}</b> · CSAT <b>{counts['upsc_csat']}</b>\n"
        "⚠️ <i>Ye original practice questions hain, asli UPSC PYQ nahi.</i>\n\n"
        "👇 <i>Paper choose karo:</i>"
    )


def _upsc_home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🇮🇳 GS Paper I (100 Q · 2 hr)", callback_data=NdaCB(a="paper", v="upscgs").pack()))
    b.row(InlineKeyboardButton(text="🧮 CSAT Paper II (80 Q · 2 hr)", callback_data=NdaCB(a="paper", v="upsccsat").pack()))
    b.row(InlineKeyboardButton(text="📚 Topic-wise (NCERT chapters)", callback_data=NdaCB(a="secs", v="upsc").pack()))
    b.row(InlineKeyboardButton(text="✍️ Written type (Hindi/English)", callback_data=NdaCB(a="wr", v="u").pack()))
    b.row(InlineKeyboardButton(text="📊 Marking scheme", callback_data=NdaCB(a="info", v="upsc").pack()))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


@router.message(Command("upsc"))
async def cmd_upsc(message: types.Message) -> None:
    bank.ensure_loaded()
    await message.answer(_upsc_home_text(), reply_markup=_upsc_home_kb())


@router.callback_query(NdaCB.filter(F.a == "upsc"))
async def cb_upsc_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, _upsc_home_text(), _upsc_home_kb())
    await cb.answer()


@router.message(Command("cet"))
async def cmd_cet(message: types.Message) -> None:
    bank.ensure_loaded()
    await message.answer(_cet_home_text(), reply_markup=_cet_home_kb())


@router.callback_query(NdaCB.filter(F.a == "cet"))
async def cb_cet_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, _cet_home_text(), _cet_home_kb())
    await cb.answer()


@router.message(Command("nda"))
async def cmd_nda(message: types.Message) -> None:
    bank.ensure_loaded()
    await message.answer(_home_text(), reply_markup=_home_kb())


@router.message(Command("resetseen"))
async def cmd_resetseen(message: types.Message) -> None:
    n = await nda_seen.reset(message.from_user.id)
    await message.answer(
        f"🔄 History reset ho gayi ({n} questions). Ab purane questions bhi dobara aa sakte hain."
    )


@router.callback_query(NdaCB.filter(F.a == "home"))
async def cb_home(cb: types.CallbackQuery) -> None:
    bank.ensure_loaded()
    await _edit(cb, _home_text(), _home_kb())
    await cb.answer()


@router.callback_query(NdaCB.filter(F.a == "info"))
async def cb_info(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    exam = callback_data.v if callback_data.v in EXTRA_EXAMS else "nda"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=_home_cb(exam).pack()))
    text = {"ssc": SSC_SCHEME_TEXT, "bank": BANK_SCHEME_TEXT, "cet": CET_SCHEME_TEXT, "upsc": UPSC_SCHEME_TEXT, "nda": SCHEME_TEXT}[exam]
    await _edit(cb, text, b.as_markup())
    await cb.answer()


@router.callback_query(NdaCB.filter(F.a == "secs"))
async def cb_sections(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    bank.ensure_loaded()
    exam = callback_data.v if callback_data.v in EXTRA_EXAMS else "nda"
    rows = engine.list_sections(bank, exam)
    b = InlineKeyboardBuilder()
    buttons = [
        InlineKeyboardButton(
            text=f"{engine.SUBJECT_ICON.get(subj, '📚')} {name} ({n})",
            callback_data=NdaCB(a="paper", v=key).pack(),
        )
        for key, name, subj, n in rows
    ]
    for i in range(0, len(buttons), 2):
        b.row(*buttons[i : i + 2])
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=_home_cb(exam).pack()))
    if exam == "ssc":
        marking = "<i>Marking: har sahi +2, galat −0.50 (SSC pattern).</i>"
    elif exam == "bank":
        marking = "<i>Marking: har sahi +1, galat −0.25 (Banking pattern).</i>"
    elif exam == "cet":
        marking = "<i>Marking: har sahi +2, galat −0.67 (1/3 negative, CET pattern).</i>"
    elif exam == "upsc":
        marking = "<i>Marking: GS sahi +2 / galat −0.67, CSAT sahi +2.5 / galat −0.83 (1/3 negative).</i>"
    else:
        marking = (
            "<i>Marking: Maths topics +2.5/−0.83, baaki topics +4/−1.33 (GAT jaisi). "
            "Reasoning sirf yahin hai, real NDA paper me nahi aata.</i>"
        )
    text = (
        f"📚 <b>{EXAM_PREFIX.get(exam, '')}Section-wise practice</b>\n"
        "Kisi ek topic ke questions alag se practice karo. Brackets me questions ki sankhya hai.\n\n"
        f"{marking}"
    )
    await _edit(cb, text, b.as_markup())
    await cb.answer()


@router.callback_query(NdaCB.filter(F.a == "paper"))
async def cb_paper(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    paper = callback_data.v
    if not engine.is_valid_paper(bank, paper):
        await cb.answer()
        return
    if engine.is_section_paper(paper):
        note = f"<i>Is topic me {len(engine.section_pool(bank, paper))} questions hain.</i>"
    elif engine.exam_of_paper(paper) == "ssc":
        note = f"<i>Full = real SSC CGL Tier-1 pattern ({_full_info(paper)}).</i>"
    elif paper == "rbi1":
        note = "<i>Full test = RBI Grade B Phase 1 pattern (200 Q · 120 min). Level chun-ne ka option aayega.</i>"
    elif paper == "rbi2":
        note = "<i>Full test = ESI 30 Q + Finance &amp; Management 30 Q (60 Q · 60 min).</i>"
    elif engine.exam_of_paper(paper) == "bank":
        note = f"<i>Full = Banking pattern ({_full_info(paper)}).</i>"
    elif engine.exam_of_paper(paper) == "cet":
        note = f"<i>Full = Rajasthan CET pattern ({_full_info(paper)}).</i>"
    elif engine.exam_of_paper(paper) == "upsc":
        note = f"<i>Full = UPSC Prelims pattern ({_full_info(paper)}).</i>"
    else:
        note = f"<i>Full paper = real NDA pattern ({_full_info(paper)}).</i>"
    text = (
        f"{_picon(paper)} "
        f"<b>{_plabel(paper)}</b>\n\n"
        "Kitne questions ka test dena hai?\n"
        f"{note}"
    )
    await _edit(cb, text, _count_kb(paper))
    await cb.answer()


def _parse_pcl(v: str):
    """'paper-count[-x[-level]]' -> (paper, count, rest list). Raises ValueError on bad data."""
    parts = v.split("-")
    return parts[0], int(parts[1]), parts[2:]


def _count_label(paper: str, count: int, level: str) -> str:
    label = ("Saare questions" if engine.is_section_paper(paper) else "Full test") if count == 0 else f"{count} questions"
    if level in ("easy", "medium", "hard"):
        label += f" · {engine.LEVEL_NAME[level]}"
    return label


@router.callback_query(NdaCB.filter(F.a == "lvl"))
async def cb_level(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    paper = callback_data.v
    if not engine.is_valid_paper(bank, paper):
        await cb.answer()
        return
    lc = engine.level_counts(bank, paper)
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🟢 Easy", callback_data=NdaCB(a="cnt", v=f"{paper}-0-e").pack()),
        InlineKeyboardButton(text="🟡 Medium", callback_data=NdaCB(a="cnt", v=f"{paper}-0-m").pack()),
        InlineKeyboardButton(text="🔴 Hard", callback_data=NdaCB(a="cnt", v=f"{paper}-0-h").pack()),
    )
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=NdaCB(a="paper", v=paper).pack()))
    note = (
        f"🟢 Easy: {lc['easy']} questions · 🔴 Hard: {lc['hard']} questions\n"
        "🟡 Medium = easy aur hard ka barabar mix.\n"
    )
    for lv_name in ("easy", "hard"):
        got, size = engine.level_fill(bank, paper, lv_name)
        if lc[lv_name] and got < size:
            note += f"<i>ℹ️ {engine.LEVEL_NAME[lv_name]} paper me {got}/{size} questions us level ke hain, baaki dusre level se bharte hain.</i>\n"
    if not lc["hard"]:
        note += "<i>⚠️ Is paper me abhi hard questions nahi hain, isliye teeno level me ek hi jaisa pool aayega.</i>\n"
    elif not lc["easy"]:
        note += "<i>⚠️ Is paper me abhi sirf hard questions hain.</i>\n"
    text = (
        f"{_picon(paper)} <b>{_plabel(paper)}</b> · Full test ({_full_info(paper)})\n\n"
        "Kaunsa level chahiye?\n"
        f"{note}"
    )
    await _edit(cb, text, b.as_markup())
    await cb.answer()


@router.callback_query(NdaCB.filter(F.a == "cnt"))
async def cb_count(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    try:
        paper, count, rest = _parse_pcl(callback_data.v)
        lv = rest[-1] if rest else "x"
        level = LEVEL_CODE[lv]
    except (ValueError, KeyError, IndexError):
        await cb.answer()
        return
    if not engine.is_valid_paper(bank, paper):
        await cb.answer()
        return
    label = _count_label(paper, count, level)
    hin, tot = engine.medium_stats(bank, paper, "hi")
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🇬🇧 English medium", callback_data=NdaCB(a="lng", v=f"{paper}-{count}-e-{lv}").pack()),
        InlineKeyboardButton(text="🇮🇳 हिंदी माध्यम", callback_data=NdaCB(a="lng", v=f"{paper}-{count}-h-{lv}").pack()),
    )
    back_to = NdaCB(a="lvl", v=paper) if lv != "x" else NdaCB(a="paper", v=paper)
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=back_to.pack()))
    text = (
        f"<b>{_plabel(paper)}</b> · {label}\n\n"
        "Kis medium me paper dena hai? Poora paper usi bhasha me aayega.\n"
        f"<i>🇮🇳 Hindi me is paper ke {hin}/{tot} questions available hain. "
        "Hindi medium me sirf wahi questions aate hain jo Hindi me hain (English/Hindi language "
        "wale sections jaise ke waise rehte hain), isliye abhi paper chhota ho sakta hai. "
        "Hindi questions roz badh rahe hain.</i>"
    )
    await _edit(cb, text, b.as_markup())
    await cb.answer()


@router.callback_query(NdaCB.filter(F.a == "lng"))
async def cb_language(cb: types.CallbackQuery, callback_data: NdaCB) -> None:
    try:
        paper, count, rest = _parse_pcl(callback_data.v)
        lcode, lv = rest[0], (rest[1] if len(rest) > 1 else "x")
        level = LEVEL_CODE[lv]
    except (ValueError, KeyError, IndexError):
        await cb.answer()
        return
    if not engine.is_valid_paper(bank, paper) or lcode not in LANG_CODE:
        await cb.answer()
        return
    if LANG_CODE[lcode] == "hi" and engine.medium_stats(bank, paper, "hi")[0] < 10:
        await cb.answer("Is paper ke questions abhi Hindi me available nahi hain. English medium choose karo.", show_alert=True)
        return
    label = _count_label(paper, count, level)
    text = (
        f"<b>{_plabel(paper)}</b> · {label} · {LANG_NAME[LANG_CODE[lcode]]}\n\n"
        "Negative marking chahiye?\n"
        + (
            "<i>ON: galat answer pe 1/4 marks kat-te hain (RBI/Banking pattern).</i>"
            if paper in ("rbi1", "rbi2", "rbiesi", "rbifm")
            else {
                "ssc": "<i>ON: har galat answer pe −0.50 marks kat-te hain (SSC pattern).</i>",
                "bank": "<i>ON: har galat answer pe −0.25 marks kat-te hain (Banking pattern).</i>",
                "cet": "<i>ON: har galat answer pe −0.67 marks kat-te hain (1/3 negative, CET pattern).</i>",
                "upsc": "<i>ON: galat answer pe 1/3 marks kat-te hain (GS −0.67, CSAT −0.83).</i>",
                "nda": "<i>ON: galat answer pe marks kat-te hain (Maths −0.83, GAT −1.33).</i>",
            }[engine.exam_of_paper(paper)]
        )
    )
    await _edit(cb, text, _neg_kb(paper, count, lcode, lv))
    await cb.answer()


# --------------------------------------------------------------------------- #
# Starting a test
# --------------------------------------------------------------------------- #
@router.callback_query(NdaCB.filter(F.a == "go"))
async def cb_go(cb: types.CallbackQuery, callback_data: NdaCB, bot: Bot) -> None:
    try:
        parts = callback_data.v.split("-")
        paper, count_s, neg_s = parts[0], parts[1], parts[2]
        count = int(count_s)
        negative = neg_s == "1"
        lang = LANG_CODE.get(parts[3] if len(parts) > 3 else "e", "en")
        level = LEVEL_CODE.get(parts[4] if len(parts) > 4 else "x", "x")
    except (ValueError, IndexError):
        await cb.answer()
        return
    if not engine.is_valid_paper(bank, paper):
        await cb.answer()
        return

    bank.ensure_loaded()
    uid = cb.from_user.id
    seen = await nda_seen.get_seen(uid)
    plan = engine.build_plan(bank, paper, count, seen=seen, lang=lang, level=level)
    if not plan.questions:
        await cb.answer("Is paper ke questions abhi bank me nahi hain.", show_alert=True)
        return

    await nda_seen.mark_seen(uid, [q.qid for q in plan.questions])
    _discard_active(uid)

    session = engine.new_session(uid, paper, negative, plan)
    session.lang = lang
    session.chat_id = cb.message.chat.id
    session.message_id = cb.message.message_id
    ACTIVE[uid] = session
    TIMERS[uid] = asyncio.create_task(_timer_watch(bot, session))

    intro = (
        f"🚀 <b>Test shuru!</b>  {_plabel(paper)} · {session.total} Q · "
        f"⏱ {engine.format_duration(session.duration_s)} · "
        f"Negative marking {'ON' if negative else 'OFF'} · {LANG_NAME[lang]}"
    )
    if level in ("easy", "medium", "hard"):
        intro += f" · {engine.LEVEL_NAME[level]}"
    if plan.shortage and lang == "hi":
        intro += (
            f"\n🇮🇳 <i>Hindi me abhi sirf {session.total} questions mile (maange gaye: {plan.requested}). "
            "Poora paper chahiye to English medium lo.</i>"
        )
    elif plan.shortage:
        intro += (
            f"\n⚠️ <i>Bank me sirf {session.total} question mile "
            f"(maange gaye: {plan.requested}).</i>"
        )
    STATS["started"] += 1
    logger.info(
        "🚀 NDA TEST START %s (@%s, id=%s) | %s | %s Q | negative=%s",
        cb.from_user.full_name, cb.from_user.username or "-", uid,
        _plabel(paper), session.total, "ON" if negative else "OFF",
    )
    if plan.repeated:
        intro += (
            f"\n♻️ <i>{plan.repeated} question pehle aa chuke hain "
            "(is topic ke naye questions khatam ho gaye).</i>"
        )
    await cb.answer("Test shuru ho gaya!")
    session.user_name = cb.from_user.full_name
    text, kb = _render_question(session)
    if cb.message.chat.type != "private":
        # Group chat: give every user their own question message, so tests never overwrite each other.
        intro = f"👤 <b>{_e(cb.from_user.full_name)}</b>\n{intro}"
        sent = await cb.message.answer(f"{intro}\n\n{text}", reply_markup=kb)
        session.chat_id = sent.chat.id
        session.message_id = sent.message_id
    else:
        await _edit(cb, f"{intro}\n\n{text}", kb)


def _discard_active(uid: int) -> None:
    old = ACTIVE.pop(uid, None)
    if old:
        old.finished = True
    task = TIMERS.pop(uid, None)
    if task and task is not asyncio.current_task():
        task.cancel()


async def _timer_watch(bot: Bot, session: engine.ExamSession) -> None:
    try:
        await asyncio.sleep(session.remaining())
    except asyncio.CancelledError:
        return
    await finish_session(bot, session, auto=True)


# --------------------------------------------------------------------------- #
# Question screen
# --------------------------------------------------------------------------- #
def _render_question(session: engine.ExamSession) -> tuple:
    idx = session.pos
    q: NdaQuestion = session.questions[idx]
    chosen = session.answers.get(idx)

    tags = [engine.SUBJECT_LABEL[q.subject], q.section]
    header = f"<b>Q {idx + 1}/{session.total}</b> · " + " · ".join(_e(t) for t in tags if t)
    if q.is_sample:
        header += " · 🧪 SAMPLE"
    elif q.paper:
        header += f" · 📌 {_e(q.paper)}"

    status = (
        f"⏳ {engine.format_duration(session.remaining())} left · "
        f"✅ {len(session.answers)}/{session.total} answered"
    )
    q_text, q_opts, _ = q.render(session.lang)
    options = "\n".join(f"<b>{LETTERS[i]})</b> {_e(opt)}" for i, opt in enumerate(q_opts))
    text = f"{header}\n{status}\n\n{_e(q_text)}\n\n{options}"

    b = InlineKeyboardBuilder()
    b.row(
        *[
            InlineKeyboardButton(
                text=("✅ " if chosen == i else "") + LETTERS[i],
                callback_data=NdaCB(a="ans", v=f"{idx}-{i}").pack(),
            )
            for i in range(4)
        ]
    )
    b.row(
        InlineKeyboardButton(text="⬅️ Prev", callback_data=NdaCB(a="nav", v="prev").pack()),
        InlineKeyboardButton(
            text="⏭ Skip" if chosen is None else "➡️ Next",
            callback_data=NdaCB(a="nav", v="next").pack(),
        ),
    )
    b.row(
        InlineKeyboardButton(text="🧹 Clear", callback_data=NdaCB(a="nav", v="clr").pack()),
        InlineKeyboardButton(text="🏁 Submit", callback_data=NdaCB(a="nav", v="sub").pack()),
    )
    return text, b.as_markup()


async def _get_active(cb: types.CallbackQuery, bot: Bot) -> Optional[engine.ExamSession]:
    session = ACTIVE.get(cb.from_user.id)
    if session is None or session.finished:
        await cb.answer("Ye test khatam ho chuka hai ya aapka nahi hai. /nda se apna test shuru karo.", show_alert=True)
        return None
    if cb.message is not None and (
        cb.message.message_id != session.message_id or cb.message.chat.id != session.chat_id
    ):
        await cb.answer("Ye aapka test message nahi hai. Apna test shuru karo (/nda, /cet ...).", show_alert=True)
        return None
    if session.expired():
        await cb.answer("⏰ Time up! Test submit ho raha hai.", show_alert=True)
        await finish_session(bot, session, auto=True)
        return None
    return session


async def _show(cb: types.CallbackQuery, session: engine.ExamSession) -> None:
    text, kb = _render_question(session)
    await _edit(cb, text, kb)


@router.callback_query(NdaCB.filter(F.a == "ans"))
async def cb_answer(cb: types.CallbackQuery, callback_data: NdaCB, bot: Bot) -> None:
    session = await _get_active(cb, bot)
    if not session:
        return
    try:
        idx_s, opt_s = callback_data.v.split("-")
        idx, opt = int(idx_s), int(opt_s)
    except ValueError:
        await cb.answer()
        return
    if idx != session.pos or not (0 <= opt <= 3):
        await cb.answer()
        return

    session.answers[idx] = opt
    await cb.answer(f"Option {LETTERS[opt]} marked")
    if session.pos < session.total - 1:
        session.pos += 1
    await _show(cb, session)


@router.callback_query(NdaCB.filter(F.a == "nav"))
async def cb_nav(cb: types.CallbackQuery, callback_data: NdaCB, bot: Bot) -> None:
    session = await _get_active(cb, bot)
    if not session:
        return
    action = callback_data.v

    if action == "next":
        if session.pos < session.total - 1:
            session.pos += 1
        else:
            await cb.answer("Ye last question hai. Submit karne ke liye 🏁 dabao.")
            return
        await cb.answer()
        await _show(cb, session)

    elif action == "prev":
        if session.pos == 0:
            await cb.answer("Ye pehla question hai.")
            return
        session.pos -= 1
        await cb.answer()
        await _show(cb, session)

    elif action == "clr":
        if session.answers.pop(session.pos, None) is None:
            await cb.answer("Is question ka koi answer marked nahi hai.")
            return
        await cb.answer("Answer clear")
        await _show(cb, session)

    elif action == "sub":
        unanswered = session.total - len(session.answers)
        b = InlineKeyboardBuilder()
        b.row(
            InlineKeyboardButton(text="✅ Haan, submit", callback_data=NdaCB(a="nav", v="yes").pack()),
            InlineKeyboardButton(text="↩️ Wapas jao", callback_data=NdaCB(a="nav", v="back").pack()),
        )
        await _edit(
            cb,
            "🏁 <b>Test submit karna hai?</b>\n\n"
            f"✅ Answered: <b>{len(session.answers)}</b>\n"
            f"⏭ Unanswered: <b>{unanswered}</b>\n"
            f"⏳ Time left: <b>{engine.format_duration(session.remaining())}</b>",
            b.as_markup(),
        )
        await cb.answer()

    elif action == "back":
        await cb.answer()
        await _show(cb, session)

    elif action == "yes":
        await cb.answer("Submitted")
        await finish_session(bot, session, auto=False)

    else:
        await cb.answer()


# --------------------------------------------------------------------------- #
# Finishing, result and review
# --------------------------------------------------------------------------- #
def _format_result(session: engine.ExamSession, res: engine.ExamResult, auto: bool) -> str:
    lines = [
        "⏰ <b>Time up! Test auto-submit ho gaya</b>" if auto else "🏁 <b>Test Result</b>",
        f"📚 {_plabel(session.paper)} · {session.total} Q · "
        f"Negative marking {'ON' if session.negative else 'OFF'}",
        "━━━━━━━━━━━━━━━━━━",
        f"✅ Sahi: <b>{res.correct}</b>",
        f"❌ Galat: <b>{res.wrong}</b>",
        f"⏭ Skip: <b>{res.skipped}</b>",
        f"🎯 Accuracy: <b>{res.accuracy}%</b> (attempted me se)",
        "━━━━━━━━━━━━━━━━━━",
        f"➕ Marks mile: <b>+{res.gained:g}</b>",
        f"➖ Negative: <b>−{res.lost:g}</b>",
        f"🏆 <b>Score: {res.score:g} / {res.max_marks:g}</b>  ({res.percentage:g}%)",
        f"⏱ Time: {engine.format_duration(res.time_taken_s)} / "
        f"{engine.format_duration(session.duration_s)}",
    ]
    if len(res.per_subject) > 1:
        lines.append("━━━━━━━━━━━━━━━━━━")
        for subject, s in res.per_subject.items():
            lines.append(
                f"{engine.SUBJECT_ICON.get(subject, '📚')} {engine.SUBJECT_LABEL[subject]}: "
                f"<b>{s.score:g}/{s.max_marks:g}</b>  "
                f"(✅{s.correct} ❌{s.wrong} ⏭{s.skipped})"
            )
    if any(q.is_sample for q in session.questions):
        lines.append("\n🧪 <i>Is test me demo SAMPLE questions the, asli NDA PYQ nahi.</i>")
    return "\n".join(lines)


def _result_kb(res: engine.ExamResult) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if res.missed_indices:
        b.row(
            InlineKeyboardButton(
                text=f"📝 Review galat/skip ({len(res.missed_indices)})",
                callback_data=NdaCB(a="rev").pack(),
            )
        )
    b.row(InlineKeyboardButton(text="🔁 Naya test", callback_data=NdaCB(a="home").pack()))
    return b.as_markup()


async def finish_session(bot: Bot, session: engine.ExamSession, auto: bool = False) -> None:
    if session.finished:
        return
    session.finished = True
    session.ended_at = time.monotonic()

    uid = session.user_id
    if ACTIVE.get(uid) is session:
        del ACTIVE[uid]
    task = TIMERS.pop(uid, None)
    if task and task is not asyncio.current_task():
        task.cancel()
    LAST[uid] = session

    res = engine.compute_result(session)
    STATS["finished"] += 1
    logger.info(
        "🏁 NDA TEST END id=%s | %s | score %g/%g | ✅%s ❌%s ⏭%s | auto=%s",
        uid, _plabel(session.paper), res.score, res.max_marks,
        res.correct, res.wrong, res.skipped, auto,
    )
    try:
        await bot.edit_message_text(
            chat_id=session.chat_id,
            message_id=session.message_id,
            text="🏁 <b>Test submit ho gaya.</b> Result neeche hai 👇",
            reply_markup=None,
        )
    except Exception:  # message may be gone/unchanged - not important
        pass
    result_text = _format_result(session, res, auto)
    if session.chat_id < 0 and session.user_name:  # group chat
        result_text = f"👤 <b>{_e(session.user_name)}</b>\n{result_text}"
    await bot.send_message(session.chat_id, result_text, reply_markup=_result_kb(res))


@router.callback_query(NdaCB.filter(F.a == "rev"))
async def cb_review(cb: types.CallbackQuery) -> None:
    session = LAST.get(cb.from_user.id)
    if session is None:
        await cb.answer("Review ke liye koi finished test nahi mila.", show_alert=True)
        return
    res = engine.compute_result(session)
    await cb.answer()

    MAX_ITEMS = 40
    blocks: List[str] = []
    for idx in res.missed_indices[:MAX_ITEMS]:
        q = session.questions[idx]
        chosen = session.answers.get(idx)
        q_text, q_opts, q_expl = q.render(session.lang)
        options = "\n".join(f"{LETTERS[i]}) {_e(o)}" for i, o in enumerate(q_opts))
        yours = "⏭ Skipped" if chosen is None else f"{LETTERS[chosen]} ❌"
        block = (
            f"<b>Q{idx + 1}.</b> {_e(q_text)}\n{options}\n"
            f"Tumhara answer: {yours} · Sahi: <b>{LETTERS[q.answer]} ✅</b>"
        )
        if q_expl:
            block += f"\n💡 {_e(q_expl)}"
        blocks.append(block[:3800])

    chunks: List[str] = []
    current = ""
    for block in blocks:
        if current and len(current) + len(block) + 2 > 3800:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{block}" if current else block
    if current:
        chunks.append(current)

    for n, chunk in enumerate(chunks):
        if n == 0:
            chunk = f"📝 <b>Review — galat / skip kiye hue questions</b>\n\n{chunk}"
        await cb.message.answer(chunk)
    if len(res.missed_indices) > MAX_ITEMS:
        await cb.message.answer(f"<i>(Sirf pehle {MAX_ITEMS} questions dikhaye gaye.)</i>")


# --------------------------------------------------------------------------- #
# Admin helper
# --------------------------------------------------------------------------- #
@router.message(Command("nda_bank"))
async def cmd_bank(message: types.Message) -> None:
    if not message.from_user or not settings.is_admin(message.from_user.id):
        return
    n = bank.load()  # reload from data/nda/*.json
    counts = bank.counts()
    by_year: Dict[str, int] = {}
    for q in bank.all():
        key = "SAMPLE" if q.is_sample else str(q.year or "no year")
        by_year[key] = by_year.get(key, 0) + 1
    years = "\n".join(f"• {k}: {v}" for k, v in sorted(by_year.items()))
    await message.answer(
        f"📚 <b>NDA bank reloaded</b>: {n} questions\n"
        f"Maths: {counts['maths']} · GAT: {counts['gat']}\n\n{years}"
    )
