import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openai import OpenAI

from src.apps.interview_policy import EXAMPLES, decide, guidance, retrieve


ROOT = Path(__file__).resolve().parents[1] / 'docs'
PERSONA = '你是林笺，一位温和细腻、有独立判断的口述史采访者。自然接话，不编造事实，不重提用户搁置的话题。只输出此刻对用户说的话，最多60字。'


def load(filename):
    return [json.loads(line) for line in (ROOT / filename).read_text().splitlines()]


def evaluate(case, complete, examples):
    turns = case['turns']
    decision = decide(turns, complete)
    example = retrieve(decision, examples)
    direct = complete(PERSONA, turns)
    guided = complete(PERSONA + guidance(decision), turns)
    assisted = complete(PERSONA + guidance(decision, example), turns) if example else guided
    return [case['id'], decision.narrating, decision.open_event, decision.intent, decision.action,
            example['id'] if example else '—', direct, guided, assisted]


def main():
    client = OpenAI(api_key=os.environ['UNIART_API_KEY'], base_url='https://uniart.fun/v1', timeout=80, max_retries=0)

    def complete(system, turns):
        messages = [{'role': 'system', 'content': system}]
        messages.extend({'role': ('user', 'assistant')[index % 2], 'content': text} for index, text in enumerate(turns))
        result = client.chat.completions.create(model='gpt-6-astra', messages=messages, max_tokens=4096).choices[0]
        if result.finish_reason != 'stop' or not result.message.content:
            raise ValueError('Incomplete response')
        return result.message.content.strip()

    examples = EXAMPLES
    cases = [case for case in load('linjian-policy-v1.jsonl') if case['id'] in ('H1', 'H3', 'R1', 'R2', 'R3')]
    cases.extend([
        {'id': 'N1', 'turns': ['我讲讲第一次登台。灯刚亮，麦克风突然没声了。']},
        {'id': 'N2', 'turns': ['最后顺利演完了，故事就到这儿。']},
        {'id': 'N3', 'turns': ['你来采访我吧。我小时候一直跟外婆住。']},
        {'id': 'N4', 'turns': ['我问她要微信。', '她给了吗？', '给了。']},
        {'id': 'N5', 'turns': ['我记得是2020年。', '你还记得是哪个季节吗？', '你在干嘛？']},
    ])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for row in pool.map(lambda case: evaluate(case, complete, examples), cases):
            print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
