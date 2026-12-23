import concurrent.futures
import itertools
import json
import os
import random

from openai import OpenAI
from src.apps.communication_skills import MOODS, choose_communication


from src.apps.interview_policy import EXAMPLES, Narrative
from src.apps.decision_engine import CharacterContext


APPRAISALS = {1: '首次上台与设备失灵同时发生，突发中断；当事人感受未知。',
              4: '用户说台下先唱，自己跟着唱完。事件已结束，是否满意未知。'}


def evolve(state, baseline, reaction):
    relaxed = [0.9 * weight + 0.1 * (label == baseline) for label, weight in zip(MOODS, state)]
    if reaction is None:
        return relaxed
    return [0.85 * weight + 0.15 * (label == reaction) for label, weight in zip(MOODS, relaxed)]


def replay(case, turns, client, persona='', *, records=None, on_turn=None):
    group, initial, trust, repeat = case
    state = [float(label == initial) for label in MOODS]
    history, recent = [], []
    if records is None:
        records = []
    narrative = Narrative()
    for index, turn in enumerate(turns):
        text = turn['input']
        history.append(dict(role='user', content=text))
        calls = []
        proposals = []

        def complete(system, dialogue):
            messages = [dict(role='system', content=system)]
            messages.extend(dict(role=('user', 'assistant')[position % 2], content=value)
                            for position, value in enumerate(dialogue))
            raw = generate(messages)
            try:
                proposal = json.loads(raw)
            except ValueError:
                proposal = None
            if isinstance(proposal, dict) and 'participation' in proposal:
                proposals.append({field: proposal.get(field) for field in (
                    'floor', 'participation', 'intent', 'operation', 'preferences', 'candidates', 'feeling_quote', 'behaviors')})
            return raw

        def generate(messages):
            response = client.chat.completions.create(model='gpt-6-astra', messages=messages, max_tokens=4096)
            choice = response.choices[0]
            calls.append(dict(model=response.model, tokens=response.usage.total_tokens if response.usage else None))
            if choice.finish_reason != 'stop' or not choice.message.content:
                raise ValueError('incomplete')
            content = choice.message.content.strip()
            if content.startswith('```') and content.endswith('```'):
                content = content.removeprefix('```json').removeprefix('```').removesuffix('```').strip()
            return content

        before = state
        mood = MOODS[state.index(max(state))] if group in ('C', 'D') else initial
        character = CharacterContext(trust=trust, emotion=mood if group != 'A' else '平静')
        dialogue = [value for row in records for value in (row['user'], row['line'])]
        narrative, decision = narrative.advance([*dialogue, text], complete, persona, character, memories=[])
        floor = decision.participation
        candidates = ()
        phrase = ''
        appraisal = ''
        reaction = None
        selected = 'none'
        if floor in ('wait', 'silent'):
            line = ''
        elif floor == 'ack':
            line = '嗯。'
        elif floor == 'reply':
            system = ('角色性格：' + persona + '。' if persona else '') + '你是小七，简短自然，不猜用户感受，不编造事实。' + narrative.guidance(decision, EXAMPLES)
            if group != 'A':
                context = choose_communication(decision, recent, mood, character,
                                               clarifying=bool(decision.question_trace.get('clarification')), text=text, personality=persona,
                                               rng=random.Random(f'{initial}:{trust}:{repeat}:{index}'))
                phrase = context.phrase
                candidates = context.skills
                system += context.guidance()
                if group in ('C', 'D'):
                    system += '持续心境权重：' + str({label: round(weight, 3) for label, weight in zip(MOODS, state) if weight})
                if group == 'D':
                    appraisal = APPRAISALS.get(index, '')
                    system += appraisal
            system += ('只输出一个JSON对象，三个字段均为字符串：line 是口语正文，emotion 只能选自'
                       + json.dumps(MOODS, ensure_ascii=False) + '，skill 必须逐字选自'
                       + json.dumps([*candidates, 'none'], ensure_ascii=False) + '。不用代码围栏。')
            for attempt in range(2):
                raw = generate([dict(role='system', content=system), *history])
                try:
                    output = json.loads(raw)
                    if not isinstance(output, dict):
                        raise ValueError('object')
                    line, reaction, selected = (output.get(key) for key in ('line', 'emotion', 'skill'))
                    if not isinstance(line, str) or not line.strip():
                        raise ValueError('line')
                    if reaction not in MOODS:
                        raise ValueError('emotion')
                    if selected not in (*candidates, 'none'):
                        raise ValueError('skill')
                    break
                except ValueError as error:
                    field = 'JSON' if isinstance(error, json.JSONDecodeError) else str(error)
                    calls[-1]['invalid'] = field
                    if attempt:
                        raise ValueError('invalid reply: ' + field) from error
                    system += '上次输出未通过校验，请重新生成，检查：' + field
        else:
            raise ValueError('unknown participation')
        if line:
            history.append(dict(role='assistant', content=line))
            recent.append(dict(reply=line, emotion=reaction if group == 'B' else mood))
        if group in ('C', 'D'):
            state = evolve(state, initial, reaction)
        records.append(dict(turn=index+1, user=text, floor=decision.floor, participation=floor,
                            temperament=narrative.temperament.model_dump() if narrative.temperament else None,
                            cue_scores=decision.candidates, selection=decision.score_skip,
                            motive=decision.focus.motive if decision.focus else None,
                            pending=narrative.pending.target if narrative.pending else None,
                            proposals=proposals, reason=decision.turn_reason, action=decision.action, intent=decision.intent,
                            line=line, reaction=reaction, calls=calls, candidates=candidates, selected=selected, phrase=phrase,
                            appraisal=appraisal, before=before if group in ('C','D') else None,
                            after=state if group in ('C','D') else None))
        if on_turn is not None:
            on_turn(records[-1])
    return records


def run(config, full=False):
    cases = list(itertools.product(config['groups'],config['initial_moods'],config['trust'], range(config['repeats']))) if full else [(group,'悲伤',85,0) for group in config['groups']]
    with OpenAI(api_key=os.environ['UNIART_API_KEY'],base_url='https://uniart.fun/v1',max_retries=0,timeout=35) as client:
        def execute(case):
            try:
                return dict(case=case, rows=replay(case,config['turns'],client))
            except Exception as error:
                return dict(case=case,error=type(error).__name__,status=getattr(error,'status_code',None))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for result in pool.map(execute,cases):
                print(json.dumps(result,ensure_ascii=False),flush=True)


if __name__ == '__main__':
    import sys
    from pathlib import Path
    run(json.loads(Path('docs/validation/xiaoqi-emotion-pilot-v1.json').read_text()),full='--full' in sys.argv)
