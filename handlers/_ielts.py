"""IELTS 학습 핸들러 — /ielts 명령 + 자연어(「공부 5」「리딩 3」「Q2 왜?」「리포트」「그만」, 진행 중 답안)
다른 핸들러와 독립. maybe_handle_ielts()가 False를 돌려주면 기존 흐름으로 넘어간다.
"""
import logging
from telegram import Update
from telegram.ext import ContextTypes

log = logging.getLogger(__name__)


async def _send(update: Update, text: str):
    from modules import ielts_tutor as T
    for part in T.split_msg(text):
        await update.message.reply_text(part, parse_mode='HTML', disable_web_page_preview=True)


async def maybe_handle_ielts(update: Update, text: str) -> bool:
    try:
        from modules import ielts_tutor as T
        kind = T.is_ielts_request(text)
        st = T._load_state()
        if kind is None and T.looks_like_answers(text, st.get('session')):
            kind = 'answer'
        if kind is None:
            return False
        if kind in ('why', 'stop') and not st.get('session'):
            return False
        if kind == 'start':
            area, n, weak = T.parse_request(text)
            await _send(update, T.build_session(area, n, weak))
        elif kind == 'answer':
            await update.message.reply_text('채점 중입니다… (원인 분석·유사 문항 생성 포함, 20~40초)')
            await _send(update, await T.grade(text))
        elif kind == 'why':
            await _send(update, await T.explain(text))
        elif kind == 'report':
            await _send(update, T.report())
        elif kind == 'stop':
            await _send(update, T.stop())
        return True
    except Exception as e:
        log.exception('[IELTS] 처리 실패')
        await update.message.reply_text(f'IELTS 기능 오류: {e}')
        return True


async def cmd_ielts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from handlers._base import check_user
    if not await check_user(update):
        return
    arg = ' '.join(context.args) if context.args else ''
    await maybe_handle_ielts(update, ('공부 ' + arg).strip())
