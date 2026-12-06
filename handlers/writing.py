"""Written (descriptive) practice, Hindi / English. Opened from every exam's home screen
("Written" type), next to the normal MCQ type.

The bot gives a topic, the user sends the text, the bot gives feedback (length, format, topic words)
and the model answer. Works in groups too: reply to the bot's topic message there.

Callback values (NdaCB a="wr"): "<x>" language menu, "<x>_hi" types, "<x>_hi_essay[_n<idx>]" topic,
"m<idx>" model answer. <x> = exam code: n(da) s(sc) b(ank) c(et) u(psc).
"""

import html
import logging

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import NavCB, NdaCB
from services import writing

logger = logging.getLogger(__name__)
router = Router(name="writing_router")

HOME_CB = {"n": "home", "s": "ssc", "b": "bnk", "c": "cet", "u": "upsc"}
EXAM_TITLE = {"n": "NDA", "s": "SSC", "b": "Banking", "c": "Rajasthan CET", "u": "UPSC"}


class WritingStates(StatesGroup):
    waiting = State()


def _e(t: str) -> str:
    return html.escape(t, quote=False)


async def _edit(cb: types.CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:  # message not modified / too old
        await cb.message.answer(text, reply_markup=kb)


def _home_text(x: str) -> str:
    writing.prompts.ensure_loaded()
    exam = writing.EXAM_CODE[x]
    n = sum(1 for p in writing.prompts.all() if p.exam in ("all", exam))
    return (
        f"✍️ <b>{EXAM_TITLE[x]} · Written (descriptive) practice</b>\n"
        "Bot topic dega, tum likhkar bhejo, bot feedback aur model answer dega.\n\n"
        f"📚 Topics: <b>{n}</b>\n"
        "<i>Feedback rule-based hai (length, format, topic words); ye teacher ki jagah nahi leta. "
        "Model answer se apna answer zaroor compare karo. Written me negative marking nahi hoti.</i>\n\n"
        "👇 Bhasha choose karo:"
    )


def _home_kb(x: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🇮🇳 हिंदी", callback_data=NdaCB(a="wr", v=f"{x}_hi").pack()),
        InlineKeyboardButton(text="🇬🇧 English", callback_data=NdaCB(a="wr", v=f"{x}_en").pack()),
    )
    b.row(InlineKeyboardButton(text="⬅️ Back (MCQ / exam home)", callback_data=NdaCB(a=HOME_CB[x]).pack()))
    return b.as_markup()


def _types_kb(x: str, lang: str) -> InlineKeyboardMarkup:
    exam = writing.EXAM_CODE[x]
    b = InlineKeyboardBuilder()
    for t in writing.prompts.types_for(lang, exam):
        b.row(
            InlineKeyboardButton(
                text=f"{writing.TYPE_LABEL[t][lang]} ({writing.prompts.count(lang, t, exam)})",
                callback_data=NdaCB(a="wr", v=f"{x}_{lang}_{t}").pack(),
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=NdaCB(a="wr", v=x).pack()))
    return b.as_markup()


@router.message(Command("writing"))
async def cmd_writing(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(_home_text("n"), reply_markup=_home_kb("n"))


@router.callback_query(NdaCB.filter(F.a == "wr"))
async def cb_writing(cb: types.CallbackQuery, callback_data: NdaCB, state: FSMContext) -> None:
    writing.prompts.ensure_loaded()
    v = callback_data.v or "n"
    if v.startswith("m") and v[1:].isdigit():  # model answer
        p = writing.prompts.get(int(v[1:]))
        if p:
            pts = "\n".join(f"• {_e(x)}" for x in p.points)
            text = (
                f"📖 <b>Model answer: {_e(p.title)}</b>\n\n<b>Kya-kya hona chahiye:</b>\n{pts}\n\n"
                f"<b>Sample:</b>\n{_e(p.model)}"
            )
            b = InlineKeyboardBuilder()
            b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
            await cb.message.answer(text[:4000], reply_markup=b.as_markup())
        await cb.answer()
        return

    parts = v.split("_")
    x = parts[0]
    if x not in writing.EXAM_CODE:
        await cb.answer()
        return
    exam = writing.EXAM_CODE[x]
    if len(parts) == 1:
        await state.clear()
        await _edit(cb, _home_text(x), _home_kb(x))
    elif len(parts) == 2 and parts[1] in ("hi", "en"):
        await state.clear()
        label = "हिंदी" if parts[1] == "hi" else "English"
        await _edit(cb, f"✍️ <b>{label} · {EXAM_TITLE[x]} written</b>\nKya likhna hai?", _types_kb(x, parts[1]))
    elif len(parts) >= 3 and parts[1] in ("hi", "en") and parts[2] in writing.TYPE_LABEL:
        lang, typ = parts[1], parts[2]
        avoid = int(parts[3][1:]) if len(parts) == 4 and parts[3][1:].isdigit() else None
        idx = writing.prompts.pick(lang, typ, avoid=avoid, exam=exam)
        if idx is None:
            await cb.answer("Is type ke topics abhi nahi hain.", show_alert=True)
            return
        p = writing.prompts.get(idx)
        await state.set_state(WritingStates.waiting)
        await state.update_data(idx=idx)
        hint = ""
        if cb.message.chat.type != "private":
            hint = "\n\n👥 <i>Group me ho to is message ko <b>Reply</b> karke apna answer bhejo.</i>"
        text = (
            f"✍️ <b>{_e(p.title)}</b>\n\n{_e(p.prompt)}\n\n"
            "👇 <b>Ab apna answer type karke bhejo</b> (paragraphs ke beech khali line chhodo)."
            f"{hint}"
        )
        b = InlineKeyboardBuilder()
        b.row(
            InlineKeyboardButton(text="👀 Model answer", callback_data=NdaCB(a="wr", v=f"m{idx}").pack()),
            InlineKeyboardButton(text="🔁 Dusra topic", callback_data=NdaCB(a="wr", v=f"{x}_{lang}_{typ}_n{idx}").pack()),
        )
        b.row(InlineKeyboardButton(text="❌ Cancel", callback_data=NdaCB(a="wr", v=f"{x}_{lang}").pack()))
        await _edit(cb, text, b.as_markup())
    await cb.answer()


@router.message(WritingStates.waiting, F.text, ~F.text.startswith("/"))
async def on_answer(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    p = writing.prompts.get(data.get("idx", -1))
    if p is None:
        await state.clear()
        return
    if writing.count_words(message.text) < 5:
        await message.answer("Answer bahut chhota hai. Poora likhkar bhejo (ya /cancel).")
        return
    fb = writing.evaluate(p, message.text)
    await state.clear()
    body = "\n".join(_e(x) for x in fb.lines)
    text = (
        f"📝 <b>{_e(p.title)}</b>\n"
        f"Score: <b>{fb.score}/{fb.out_of}</b> · Words: <b>{fb.words}</b>\n\n{body}\n\n"
        "<i>Ye automatic check hai. Model answer se apna answer compare karo.</i>"
    )
    idx = writing.prompts.index_of(p.pid)
    code = next((k for k, v in writing.EXAM_CODE.items() if v == p.exam), "n")
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📖 Model answer", callback_data=NdaCB(a="wr", v=f"m{idx}").pack()),
        InlineKeyboardButton(text="🔁 Naya topic", callback_data=NdaCB(a="wr", v=f"{code}_{p.lang}_{p.type}_n{idx}").pack()),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    await message.reply(text, reply_markup=b.as_markup())
