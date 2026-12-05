"""Writing practice (Hindi / English): the bot gives a topic, the user sends the text, the bot gives
feedback (length, format, topic words) and the model answer.

Works in private chat and in groups. In a group, reply to the bot's topic message so the bot can see
the answer even when Telegram privacy mode is on.
"""

import html
import logging

from aiogram import F, Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import NavCB, NdaCB
from services import writing

logger = logging.getLogger(__name__)
router = Router(name="writing_router")


class WritingStates(StatesGroup):
    waiting = State()


def _e(t: str) -> str:
    return html.escape(t, quote=False)


async def _edit(cb: types.CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:  # message not modified / too old
        await cb.message.answer(text, reply_markup=kb)


def _home_text() -> str:
    writing.prompts.ensure_loaded()
    n = len(writing.prompts.all())
    return (
        "✍️ <b>Writing Practice</b>\n"
        "Essay, letter, paragraph ya precis: bot topic dega, tum likhkar bhejo, bot feedback aur model answer dega.\n\n"
        f"📚 Topics in bank: <b>{n}</b>\n"
        "<i>Feedback rule-based hai (length, format, topic words). Ye teacher ki jagah nahi leta, "
        "model answer se apna answer zaroor compare karo.</i>\n\n"
        "👇 Bhasha choose karo:"
    )


def _home_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🇮🇳 हिंदी", callback_data=NdaCB(a="wr", v="hi").pack()),
        InlineKeyboardButton(text="🔤 English", callback_data=NdaCB(a="wr", v="en").pack()),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    return b.as_markup()


def _types_kb(lang: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for t in writing.prompts.types_for(lang):
        b.row(
            InlineKeyboardButton(
                text=f"{writing.TYPE_LABEL[t][lang]} ({writing.prompts.count(lang, t)})",
                callback_data=NdaCB(a="wr", v=f"{lang}-{t}").pack(),
            )
        )
    b.row(InlineKeyboardButton(text="⬅️ Back", callback_data=NdaCB(a="wr").pack()))
    return b.as_markup()


@router.message(Command("writing"))
async def cmd_writing(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(_home_text(), reply_markup=_home_kb())


@router.callback_query(NdaCB.filter(F.a == "wr"))
async def cb_writing(cb: types.CallbackQuery, callback_data: NdaCB, state: FSMContext) -> None:
    writing.prompts.ensure_loaded()
    v = callback_data.v
    if v == "":
        await state.clear()
        await _edit(cb, _home_text(), _home_kb())
    elif v in ("hi", "en"):
        await state.clear()
        label = "हिंदी" if v == "hi" else "English"
        await _edit(cb, f"✍️ <b>{label} writing</b>\nKya likhna hai?", _types_kb(v))
    elif v.startswith("m") and v[1:].isdigit():  # model answer
        p = writing.prompts.get(int(v[1:]))
        if p:
            pts = "\n".join(f"• {_e(x)}" for x in p.points)
            text = (
                f"📖 <b>Model answer: {_e(p.title)}</b>\n\n<b>Kya-kya hona chahiye:</b>\n{pts}\n\n"
                f"<b>Sample:</b>\n{_e(p.model)}"
            )
            b = InlineKeyboardBuilder()
            b.row(InlineKeyboardButton(text="🔁 Naya topic", callback_data=NdaCB(a="wr", v=f"{p.lang}-{p.type}-n{writing.prompts.index_of(p.pid)}").pack()))
            b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
            await cb.message.answer(text[:4000], reply_markup=b.as_markup())
    else:
        parts = v.split("-")
        if len(parts) >= 2 and parts[0] in ("hi", "en") and parts[1] in writing.TYPE_LABEL:
            lang, typ = parts[0], parts[1]
            avoid = int(parts[2][1:]) if len(parts) == 3 and parts[2][1:].isdigit() else None
            idx = writing.prompts.pick(lang, typ, avoid=avoid)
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
                InlineKeyboardButton(text="🔁 Dusra topic", callback_data=NdaCB(a="wr", v=f"{lang}-{typ}-n{idx}").pack()),
            )
            b.row(InlineKeyboardButton(text="❌ Cancel", callback_data=NdaCB(a="wr", v=lang).pack()))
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
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📖 Model answer", callback_data=NdaCB(a="wr", v=f"m{idx}").pack()),
        InlineKeyboardButton(text="🔁 Naya topic", callback_data=NdaCB(a="wr", v=f"{p.lang}-{p.type}-n{idx}").pack()),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data=NavCB(to="menu").pack()))
    await message.reply(text, reply_markup=b.as_markup())
