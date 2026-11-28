"""IELTS 학습 튜터 (텔레그램용)
- 교재 문제은행(wiki/60_DigitalLife/IELTS_독학교재/_bank/ielts_bank.json)에서 출제 (교재 docx는 건드리지 않음)
- 채점 → 틀린 원인 세부 분석(원인 꼬리표) → 같은 원인을 노리는 유사 문항 생성 → 간격 반복
- "Q2 왜?" 요청 시 근거·연결·오답 이유·일반 규칙 4단 설명
상태: ~/.hermes/ielts/state.json   LLM: LLMInterface(deepseek) — 로컬 Qwen 폴백 없음, 실패 시 명시적으로 알림
"""
import json, os, re, random, time, datetime
from pathlib import Path

BANK = Path.home() / 'Applications/Mjobsidian/wiki/60_DigitalLife/IELTS_독학교재/_bank/ielts_bank.json'
STATE = Path.home() / '.hermes/ielts/state.json'
TODAY = lambda: datetime.date.today().isoformat()

AREA_WORDS = {
    'reading': ['리딩', '독해', 'reading'], 'listening': ['리스닝', '듣기', 'listening'],
    'speaking': ['스피킹', '말하기', 'speaking'], 'writing': ['라이팅', '쓰기', 'writing'],
    'vocab': ['단어', '어휘', '연어', 'vocab'], 'grammar': ['문법', 'grammar'],
}
TRIGGERS = ['공부', '아이엘츠', 'ielts', '약점', '복습'] + [w for ws in AREA_WORDS.values() for w in ws]

# 틀린 원인 분류(세부) — LLM이 이 중에서 고르게 한다
CAUSES = {
    'reading': ['NG-상식추론', 'NG-비교대상부재간과', '수량어놓침(all/some/only)', '시제·빈도어놓침', 'FALSE를NG로(반대정보간과)',
                '단어수지시무시', '품사예측실패', '패러프레이징위치못찾음', '헤딩-세부정보에끌림', '객관식-지문단어복붙함정'],
    'listening': ['숫자강세(13/30)', '정정함정(sorry/actually)', '철자오류', '복수형-s누락', '부정·취소된선택지', '과거계획vs최종결정', '화자합의지점놓침', '단어수초과'],
    'vocab': ['연어결합오류', '뜻혼동', '철자오류', '품사오류'],
    'grammar': ['관사', '수일치', '시제', '전치사', '관계사', '접속사중복', '어순·문장구조'],
    'speaking': ['답변확장부족', '어휘반복·단순', '시제오류', '연결어부족', '질문이탈'],
    'writing': ['Overview·입장누락', '문단구성', '어휘반복', '문법정확성', '과제요구불충족'],
}


# ───────────────────────── 저장소
def _load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding='utf-8'))
    return {'items': {}, 'causes': {}, 'session': None, 'generated': {}, 'log': []}


def _save_state(s):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(STATE)


def _bank():
    return json.loads(BANK.read_text(encoding='utf-8'))['items']


# ───────────────────────── LLM
async def _llm(prompt, max_tokens=900):
    """NVIDIA API 모델을 순서대로 시도. 로컬 Qwen 폴백 없음 — 전부 실패하면 예외로 명시.
    2026-11-27: 봇 기본 엔진(NVIDIA gpt-oss-20b)은 2026-11-18 EOL(410), DeepSeek 키는 401로 둘 다 불가 → 직접 모델 지정."""
    import asyncio
    from modules.llm_engines import nvidia_client
    if not nvidia_client:
        raise RuntimeError('NVIDIA 클라이언트 미초기화')
    models = [m.strip() for m in os.getenv('IELTS_LLM_MODELS', 'z-ai/glm-5.3-flash,mistralai/mistral-large-4-1t-a52b,moonshotai/kimi-k3.1-pro').split(',') if m.strip()]
    loop = asyncio.get_running_loop(); errs = []
    for mid in models:
        try:
            r = await asyncio.wait_for(loop.run_in_executor(None, lambda: nvidia_client.chat.completions.create(
                model=mid, messages=[{'role': 'user', 'content': prompt}], temperature=0.3, max_tokens=max_tokens)), timeout=90)
            txt = (r.choices[0].message.content or '').strip()
            if txt:
                return txt
            errs.append(f'{mid}: 빈 응답')
        except Exception as e:
            errs.append(f'{mid}: {str(e)[:80]}')
    raise RuntimeError('LLM 호출 실패 — ' + ' | '.join(errs))


def _json_from(text):
    m = re.search(r'\{.*\}|\[.*\]', text, re.S)
    return json.loads(m.group(0)) if m else None


# ───────────────────────── 요청 해석
def is_ielts_request(text):
    t = text.strip().lower()
    if re.match(r'^q?\d+\s*(번)?\s*(왜|설명)', t):
        return 'why'
    if t in ('리포트', 'ielts 리포트', '아이엘츠 리포트', '약점 리포트'):
        return 'report'
    if t in ('그만', '종료', 'ielts 종료'):
        return 'stop'
    words = '|'.join(re.escape(w) for w in TRIGGERS)
    if re.fullmatch(rf'(아이엘츠\s*|ielts\s*)?({words})(만)?\s*(\d+)?\s*(개|문제|문항)?(만)?\s*(줘|주세요)?', t):
        return 'start'
    return None


def parse_request(text):
    t = text.lower()
    area = None
    for a, ws in AREA_WORDS.items():
        if any(w in t for w in ws):
            area = a; break
    m = re.search(r'(\d+)', t)
    n = max(1, min(int(m.group(1)), 15)) if m else 5
    weak = ('약점' in t)
    return area, n, weak


def looks_like_answers(text, session):
    if not session or session.get('answered'):
        return False
    return bool(re.match(r'^\s*(q?1\s*[\.\):\-]?\s*\S|1\s)', text.strip(), re.I)) or ('/' in text and re.search(r'\b1\b', text))


# ───────────────────────── 출제
def _due(st, code):
    it = st['items'].get(code)
    return it and it.get('due', '9999') <= TODAY()


def _present(it, idx):
    a = it['area']; q = it['question']
    head = f"<b>Q{idx} [{it['code']}]</b>"
    if it['type'] == 'vocab':
        ex = re.sub(re.escape(it['answer']), '_' * 8, it['example'], flags=re.I)
        return f"{head} 어휘 — 빈칸 연어? ({it['question']})\n{ex}"
    ctx = ''
    if it.get('context'):
        m = re.search(r'Paragraph ([A-G])', it.get('explain', ''))
        if m:
            pm = re.search(rf'Paragraph {m.group(1)}: (.*?)(?=\nParagraph [A-G]:|\Z)', it['context'], re.S)
            ctx = pm.group(1).strip() if pm else ''
        if not ctx:
            ctx = it['context'][:900]
        ctx = '\n<i>' + _esc(ctx[:900]) + '</i>'
    label = {'reading': '리딩', 'listening': '리스닝(스크립트)', 'speaking': '스피킹', 'writing': '라이팅', 'grammar': '문법', 'vocab': '어휘'}[a]
    return f"{head} {label}{ctx}\n{_esc(q)}"


def _esc(s):
    return (s or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def build_session(area=None, n=5, weak_only=False):
    st = _load_state(); bank = _bank()
    pool = [i for i in bank if (area is None or i['area'] == area) and i['type'] not in ('writing',)]
    if area == 'writing':
        pool = [i for i in bank if i['area'] == 'writing']
    gen = [g for g in st['generated'].values() if not g.get('used') and (area is None or g['area'] == area)]
    due = [i for i in pool if _due(st, i['code'])]
    unseen = [i for i in pool if i['code'] not in st['items']]
    random.shuffle(unseen)
    n_weak = n if weak_only else max(0, round(n * 0.6))
    picked = (gen[:n_weak] + due)[:n_weak] if (gen or due) else []
    rest = n - len(picked)
    n_rev = 0 if weak_only else min(rest, round(n * 0.3))
    reviewed = [i for i in pool if i['code'] in st['items'] and i not in picked]
    random.shuffle(reviewed)
    picked += reviewed[:n_rev]
    picked += [u for u in unseen if u not in picked][: n - len(picked)]
    picked = picked[:n]
    for g in picked:
        if g['code'].startswith('SIM-'):
            st['generated'][g['code']]['used'] = True
    st['session'] = {'started': time.time(), 'items': picked, 'answered': False, 'results': []}
    _save_state(st)
    lines = [f"📘 <b>IELTS 학습</b> · {len(picked)}문항" + (f" · {area}" if area else '') + (" · 약점 집중" if weak_only else '')]
    for k, it in enumerate(picked, 1):
        lines.append(_present(it, k))
    lines.append("✍️ 답장: <code>1 답 / 2 답 / …</code> (줄바꿈도 가능)\n❓ 근거가 궁금하면 「Q2 왜?」 · 끝내려면 「그만」")
    return '\n\n'.join(lines)


# ───────────────────────── 채점
def _split_answers(text, n):
    parts = re.split(r'\s*/\s*|\n', text.strip())
    out = {}
    for p in parts:
        m = re.match(r'^\s*q?(\d+)\s*[\.\):\-]?\s*(.*)$', p.strip(), re.I | re.S)
        if m:
            out[int(m.group(1))] = m.group(2).strip()
    return out


def _norm(s):
    s = (s or '').lower()
    s = re.sub(r'\(.*?\)', ' ', s)
    s = re.sub(r'[£$€,\.\'"’]', '', s)
    s = re.sub(r'\b(the|a|an)\b', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def _objective_ok(it, ans):
    gold = it['answer']
    golds = [g for g in re.split(r'\s*/\s*|\s+또는\s+|\(또는\s*|\)', gold) if g.strip()]
    a = _norm(ans)
    if not a:
        return False
    for g in [gold] + golds:
        gn = _norm(g)
        if gn and (a == gn or (len(a) > 2 and (a == gn.split(' ')[0] or gn.startswith(a + ' ')) and it['type'] in ('mcq', 'matching'))):
            return True
        if it['type'] in ('mcq', 'matching') and re.match(r'^\(?([a-hivx]+)\)?', g.strip(), re.I):
            if re.match(r'^\(?([a-hivx]+)\)?', g.strip(), re.I).group(1).lower() == re.sub(r'[()]', '', a).split(' ')[0]:
                return True
    return False


OPEN_TYPES = ('speaking', 'writing', 'rewrite', 'error', 'short')


async def grade(text):
    st = _load_state(); se = st.get('session')
    if not se:
        return '진행 중인 문항이 없습니다. 「공부 5」처럼 요청해 주세요.'
    ans = _split_answers(text, len(se['items']))
    out, wrong_for_gen = ['🧪 <b>채점 결과</b>'], []
    for k, it in enumerate(se['items'], 1):
        a = ans.get(k, '')
        rec = st['items'].setdefault(it['code'], {'seen': 0, 'right': 0, 'wrong': 0, 'causes': []})
        rec['seen'] += 1
        if it['type'] in OPEN_TYPES and it['area'] in ('speaking', 'writing', 'grammar') or (it['type'] in ('short', 'rewrite', 'error') and len(it['answer']) > 25):
            fb = await _open_feedback(it, a)
            ok = fb.get('ok', False)
            cause = fb.get('cause')
            out.append(f"{'✅' if ok else '🗣'} <b>Q{k}</b> {_esc(fb.get('feedback', ''))}"
                       + (f"\n   🔎 원인: <b>[{it['area']}-{_esc(cause)}]</b>" if cause and not ok else '')
                       + (f"\n   ✨ 고득점 예: {_esc(fb.get('better', ''))}" if fb.get('better') else ''))
        else:
            ok = _objective_ok(it, a)
            if ok:
                out.append(f"✅ <b>Q{k}</b> 정답 — {_esc(it['answer'])}")
                cause = None
            else:
                cause = await _diagnose(it, a)
                out.append(f"❌ <b>Q{k}</b> 내 답 {_esc(a or '(무응답)')} → 정답 <b>{_esc(it['answer'])}</b>\n   🔎 틀린 원인: <b>[{it['area']}-{_esc(cause)}]</b>")
        rec['right' if ok else 'wrong'] += 1
        rec['last'] = TODAY()
        rec['due'] = (datetime.date.today() + datetime.timedelta(days=14 if ok else 3)).isoformat()
        if cause and not ok:
            rec['causes'].append(cause)
            c = st['causes'].setdefault(f"{it['area']}:{cause}", {'wrong': 0, 'right': 0})
            c['wrong'] += 1
            wrong_for_gen.append((it, a, cause))
        elif ok:
            for c0 in set(rec.get('causes', [])):
                st['causes'].setdefault(f"{it['area']}:{c0}", {'wrong': 0, 'right': 0})['right'] += 1
        se['results'].append({'q': k, 'code': it['code'], 'ans': a, 'ok': ok, 'cause': cause})
    se['answered'] = True
    st['session'] = se
    st['log'].append({'date': TODAY(), 'n': len(se['items']), 'right': sum(r['ok'] for r in se['results'])})
    _save_state(st)
    if wrong_for_gen:
        made = await _generate_similar(wrong_for_gen)
        if made:
            out.append('📌 <b>약점 맞춤 새 문항 생성 완료</b> — 다음 「공부」 때 먼저 나옵니다:\n' + '\n'.join(f"• [{g['code']}] {_esc(g['cause'])}" for g in made))
    right = sum(r['ok'] for r in se['results'])
    out.append(f"📊 {right}/{len(se['items'])} 정답 · 틀린 문항은 3일 뒤, 맞은 문항은 2주 뒤 다시 나옵니다. 「Q번호 왜?」로 근거 설명.")
    return '\n\n'.join(out)


async def _diagnose(it, ans):
    causes = CAUSES.get(it['area'], [])
    p = (f"IELTS {it['area']} 문항을 학습자가 틀렸다. 틀린 원인을 아래 목록에서 하나만 골라 그 이름만 출력하라(목록 밖이면 6단어 이내 한국어로).\n"
         f"목록: {causes}\n문제: {it['question']}\n정답: {it['answer']}\n학습자 답: {ans}\n교재 해설: {it.get('explain','')[:500]}\n"
         f"지문/스크립트 발췌: {it.get('context','')[:1200]}")
    try:
        r = (await _llm(p, 60)).strip().strip('"[]` ')
        return r.split('\n')[0][:40] or '원인미상'
    except Exception:
        return '원인분석실패(LLM)'


async def _open_feedback(it, ans):
    causes = CAUSES.get(it['area'], [])
    p = ("너는 IELTS 시험관이다. 공식 채점 기준(Fluency&Coherence, Lexical Resource, Grammatical Range&Accuracy, Pronunciation/Task) 관점에서 "
         "학습자 답을 평가하고 JSON만 출력하라: {\"ok\": true|false, \"feedback\": \"한국어 2문장\", \"cause\": \"목록 중 하나(ok면 null)\", \"better\": \"고쳐 쓴 영어 1~2문장\"}\n"
         f"원인 목록: {causes}\n문항: {it['question']}\n모범 답/정답: {it['answer'][:700]}\n학습자 답: {ans or '(무응답)'}")
    try:
        j = _json_from(await _llm(p, 500)) or {}
        return j
    except Exception as e:
        return {'ok': False, 'feedback': f'채점 실패: {e}', 'cause': None}


async def _generate_similar(wrongs):
    st = _load_state(); made = []
    for it, ans, cause in wrongs[:4]:
        p = ("IELTS 학습자가 아래 문항을 틀렸고 원인은 '" + cause + "'이다. 같은 원인을 정확히 노리는 새 문항 1개를 만들어라. "
             "새 소재로(원문 문장 재사용 금지), 짧은 지문/스크립트 2~4문장 포함, 정답은 지문으로 판별 가능해야 한다. "
             "JSON만 출력: {\"question\": \"지문 또는 스크립트 + 문제(영어, 지시문 포함)\", \"answer\": \"정답\", \"explain\": \"한국어 해설: 근거 문장 인용→연결→오답 함정 설명→일반 규칙 1줄\"}\n"
             f"원문항: {it['question']}\n정답: {it['answer']}\n학습자 답: {ans}\n유형: {it['type']}")
        try:
            j = _json_from(await _llm(p, 700))
        except Exception:
            j = None
        if not j or not j.get('question') or not j.get('answer'):
            continue
        code = f"SIM-{len(st['generated']) + 1:03d}"
        g = {'code': code, 'area': it['area'], 'type': it['type'], 'question': j['question'], 'answer': j['answer'],
             'explain': j.get('explain', ''), 'context': '', 'cause': cause, 'from': it['code'], 'used': False, 'created': TODAY()}
        st['generated'][code] = g; made.append(g)
    _save_state(st)
    return made


# ───────────────────────── 왜?
async def explain(text):
    st = _load_state(); se = st.get('session')
    m = re.search(r'(\d+)', text)
    if not se or not m:
        return '설명할 문항이 없습니다. 「Q2 왜?」처럼 최근 문항 번호로 물어봐 주세요.'
    k = int(m.group(1))
    if not 1 <= k <= len(se['items']):
        return f'최근 문항은 Q1~Q{len(se["items"])}입니다.'
    it = se['items'][k - 1]
    res = next((r for r in se.get('results', []) if r['q'] == k), None)
    mine = res['ans'] if res else '(아직 답 안 함)'
    p = ("IELTS 문항의 정답 근거를 학습자에게 한국어로 설명하라. 반드시 4단계 형식:\n① 근거: 지문/스크립트의 해당 문장을 영어 원문 그대로 인용\n"
         "② 연결: 문제 표현과 지문 표현의 패러프레이징 대응\n③ 내 답이 틀린/맞은 이유(학습자 답 기준)\n④ 일반 규칙: 다음에도 쓰는 판별 규칙 1줄\n"
         "지문에 없는 내용을 지어내지 말 것.\n"
         f"문제: {it['question']}\n정답: {it['answer']}\n학습자 답: {mine}\n교재 해설: {it.get('explain','')[:600]}\n지문/스크립트: {it.get('context','')[:3000]}")
    try:
        body = await _llm(p, 700)
    except Exception as e:
        return f'설명 생성 실패: {e}\n교재 해설: {_esc(it.get("explain",""))}'
    rec = st['items'].setdefault(it['code'], {'seen': 0, 'right': 0, 'wrong': 0, 'causes': []})
    rec['why'] = rec.get('why', 0) + 1
    _save_state(st)
    return f"💬 <b>Q{k} [{it['code']}] 왜 정답이 {_esc(it['answer'][:60])}인가</b>\n\n{_esc(body)}"


# ───────────────────────── 리포트
def report():
    st = _load_state()
    if not st['causes'] and not st['log']:
        return '아직 기록이 없습니다. 「공부 5」로 시작해 보세요.'
    rows = sorted(st['causes'].items(), key=lambda kv: -kv[1]['wrong'])[:10]
    lines = ['📊 <b>IELTS 약점 리포트</b>']
    for k, v in rows:
        tot = v['wrong'] + v['right']
        lines.append(f"• {_esc(k)} — 오답 {v['wrong']} / 이후 정답 {v['right']} ({round(100 * v['right'] / tot) if tot else 0}% 극복)")
    week = [l for l in st['log'] if l['date'] >= (datetime.date.today() - datetime.timedelta(days=7)).isoformat()]
    if week:
        n = sum(l['n'] for l in week); r = sum(l['right'] for l in week)
        lines.append(f"\n최근 7일: {len(week)}회 · {n}문항 · 정답률 {round(100 * r / n) if n else 0}%")
    due = sum(1 for v in st['items'].values() if v.get('due', '9999') <= TODAY())
    lines.append(f"오늘 복습 대상: {due}문항 · 대기 중 유사문항: {sum(1 for g in st['generated'].values() if not g.get('used'))}개")
    return '\n'.join(lines)


def stop():
    st = _load_state(); st['session'] = None; _save_state(st)
    return '수고하셨습니다. 기록은 저장됐습니다. 「리포트」로 약점을 확인할 수 있어요.'


def split_msg(text, limit=3800):
    out, cur = [], ''
    for block in text.split('\n\n'):
        if len(cur) + len(block) + 2 > limit and cur:
            out.append(cur); cur = block
        else:
            cur = (cur + '\n\n' + block) if cur else block
    if cur:
        out.append(cur)
    return out
