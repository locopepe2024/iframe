import json
from dataclasses import asdict

import pytest

from src.apps.interview_policy import Narrative
from src.apps.personal_agents import NarrativeSnapshot, clarification_sources


def test_listen_across_refresh_until_speaker_hands_back_floor():
    signal = dict(topic='登台', transition='follow', mode='keep', floor='yielded', intent='story',
                  narrating=True, open_event=True, participation='reply', awaiting_finish=False)
    state, decision = Narrative().advance(['先听我讲完，别问。'], lambda *_: json.dumps(signal))
    assert state.awaiting_finish and decision.participation == 'wait'
    state = Narrative(**dict(NarrativeSnapshot(**asdict(state))))
    for text in ['台下的人先唱了起来，我就跟着唱完了。', '他说：“我讲完了。”', '如果我说完了，你就可以问。']:
        state, decision = state.advance([text], lambda *_: json.dumps(dict(signal, transition='close')))
        assert state.awaiting_finish and decision.participation == 'wait'
    state, decision = state.advance(['讲完啦。你听到这儿有什么感觉？'], lambda *_: json.dumps(dict(signal, intent='opinion')))
    assert not state.awaiting_finish and decision.participation == 'reply'


@pytest.mark.parametrize('text,expected', [
    ('我跟着他们唱完了。', 'wait'), ('她问：“你怎么看？”', 'wait'), ('我还没说完。', 'wait'),
    ('我讲完了，你说吧。', 'reply'), ('讲完啦。你听到这儿有什么感觉？', 'reply'),
    ('你知道吗，那时台下还有个人。', 'wait'), ('你知道吗，我还想接着讲。', 'wait'),
    ('你知道吗，那时台下还有个人。你怎么看？', 'reply'),
])
def test_explicit_listening_survives_misclassified_opinion(text, expected):
    signal = dict(topic='登台', transition='follow', mode='keep', floor='yielded', intent='opinion',
                  narrating=False, open_event=False, participation='reply', awaiting_finish=False)
    state, decision = Narrative(awaiting_finish=True).advance([text], lambda *_: json.dumps(signal))
    assert decision.participation == expected
    assert state.awaiting_finish == (expected == 'wait')


def test_interview_reaction_needs_current_evidence_and_permission():
    signal = dict(topic='旅行', transition='follow', mode='keep', intent='interview', participation='reply',
                  floor='yielded', narrating=False, open_event=False, operation='keep', interview_reaction='鞋跑丢了')
    def replay(text, **changes):
        return Narrative().advance([text], lambda *_: json.dumps(dict(signal, **changes)))

    text = '赶车时鞋跑丢了，哈哈。'
    state, decision = replay(text)
    assert decision.action == 'share' and decision.participation == 'reply' and not decision.focus
    assert '不提问' in state.guidance(decision, {})
    assert replay(text + '继续问我。')[1].action == 'probe'
    assert replay('没赶上车。')[1].action == 'probe'
    assert replay(text, floor='held')[1].participation == 'wait'
    assert replay(text, mode='quiet')[1].participation == 'silent'


@pytest.mark.parametrize('trait,motive', [('analytical', 'fact'), ('empathy', 'emotion'), ('sociability', 'relationship')])
def test_interview_personality_ranks_same_evidence(trait, motive):
    text = '我还换过大概六所学校。'
    candidates = [dict(motive=kind, stimulus='六所学校', target=goal, goal=goal, salience=4, explicit=False)
                  for kind, goal in [('fact', '原因'), ('emotion', '感受'), ('relationship', '同学关系')]]
    signal = dict(topic='学校', transition='follow', mode='keep', intent='interview', participation='reply',
                  floor='yielded', narrating=False, open_event=False, operation='offer', candidates=candidates,
                  temperament=dict(sensitivity=50, tolerance=50, curiosity=75, **{trait: 95}))
    state, decision = Narrative().advance([text], lambda *_: json.dumps(signal), trait)
    assert decision.focus and decision.focus.motive == motive
    signal['temperament'].update(curiosity=30, restraint=90)
    state, decision = Narrative().advance([text], lambda *_: json.dumps(signal), trait)
    assert decision.action == 'share' and state.pending and state.pending.motive == motive


def test_interview_feeling_competes_with_question_without_losing_it():
    text = '其实那天特别想家，后来我找邻居借了口锅。'
    signal = dict(topic='搬家', transition='follow', mode='keep', intent='interview', participation='reply',
                  floor='yielded', narrating=False, open_event=False, operation='offer', feeling_quote='特别想家',
                  behaviors=dict(comfort=80, ask=80), preferences=dict(emotion=3, relationship=1),
                  candidates=[dict(stimulus='找邻居借了口锅', target='邻居', goal='邻居的反应',
                                   motive='relationship', salience=5, explicit=False)])

    def replay(message, **changes):
        return Narrative().advance([message], lambda *_: json.dumps(dict(signal, **changes)))

    state, decision = replay(text)
    assert decision.action == 'comfort' and not decision.focus and state.pending
    assert '不提问' in state.guidance(decision, {})
    assert replay(text, feeling_quote='很委屈')[1].action == 'ask'
    assert replay(text, preferences=dict(emotion=0, relationship=3))[1].action == 'ask'
    assert replay(text + '继续问我。')[1].action == 'ask'
    assert replay(text, floor='held')[1].participation == 'wait'


def test_interview_pauses_after_actual_questions_but_respects_invitation():
    state = Narrative(current='项目', topics={'项目': 'open'})
    turns = ['上学时做过项目。', '做了什么？', '风洞。', '怎么调速的？', '我烧了好几根保险丝。']
    signal = dict(topic='项目', transition='follow', mode='keep', intent='interview', participation='reply',
                  floor='yielded', narrating=False, open_event=False, operation='offer',
                  candidates=[dict(stimulus='保险丝', target='保险丝', goal='如何处理',
                                   motive='fact', salience=5, explicit=False)])

    def replay(history):
        return state.advance(history, lambda *_: json.dumps(signal))

    updated, decision = replay(turns)
    assert decision.action == 'share' and updated.pending and not decision.focus
    assert '不提问' in updated.guidance(decision, {})
    assert replay([*turns[:-1], turns[-1] + '继续问我。'])[1].action == 'ask'
    assert replay([*turns[:3], '原来是风洞啊。', turns[-1]])[1].action == 'ask'
    signal.update(operation='keep', candidates=[], behaviors=dict(share=90, ask=35))
    history = [*turns, '后来呢？', '后来又试了几次。']
    retained, reaction = updated.advance(history, lambda *_: json.dumps(signal))
    assert reaction.action == 'share' and retained.pending == updated.pending


def test_optional_listen_leaves_room_after_one_response():
    signal = dict(topic='登台', transition='follow', mode='keep', floor='yielded', intent='story', operation='keep',
                  narrating=True, open_event=True, participation='reply', behaviors={'listen': 95})
    turns = ['今天想跟你聊聊第一次登台。']
    state, decision = Narrative().advance(turns, lambda *_: json.dumps(signal))
    assert decision.turn_reason == 'light_reply' and '不追问' in state.guidance(decision, {})
    turns.extend(['好啊，我听着。', '麦克风没声了。'])
    assert state.advance(turns, lambda *_: json.dumps(signal))[1].participation == 'silent'
    for floor in ('held', 'uncertain'):
        assert Narrative().advance(turns, lambda *_: json.dumps(dict(signal, floor=floor)))[1].participation == 'wait'


def test_year_conflict_and_answer_survive_history_window():
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    turns = ['我家第一次搬家是在1995年。', '嗯，我在听。', '我家第一次搬家是在1998年。我讲完了，你想问些什么？']
    signal = dict(topic='搬家', transition='close', mode='keep', floor='yielded', intent='interview',
                  narrating=False, open_event=False, participation='reply')
    state, decision = state.advance(turns, lambda *_: json.dumps(signal))
    assert decision.question_trace['clarification'] == 'selected'
    assert decision.focus.target == state.questions[0].target
    answer = '我刚才说错了，1995年是第一次，1998年是第二次。'
    turns.extend(['第一次是哪一年？', answer])
    signal.update(intent='story', transition='follow', behaviors={'ask': 100}, operation='release',
                  question_updates=[dict(index=0, action='answered', evidence=answer)])
    state, decision = state.advance(turns, lambda *_: json.dumps(signal))
    assert not decision.focus and decision.question_trace['clarification'] == 'acknowledged'
    assert not state.questions and not state.pending
    state = Narrative(**dict(NarrativeSnapshot.model_validate_json(NarrativeSnapshot(**asdict(state)).model_dump_json())))
    turns.extend(['明白了。'] + ['继续。', '嗯。'] * 9 + ['第一次是哪年？'])
    def recall(prompt, history):
        assert answer not in history and answer in prompt
        return json.dumps({**signal, 'intent': 'opinion', 'question_updates': []})
    state, decision = state.advance(turns, recall)
    assert clarification_sources(state)[0]['content'] == answer
    assert not decision.focus


@pytest.mark.parametrize('text', ['我家第二次搬家是在1998年。', '我第一次搬家是在1998年。',
                                  '我家第一次搬家是在1998年吗？', '我家第一次搬家是在1998年。刚才说错了。'])
def test_year_difference_alone_does_not_create_clarification(text):
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    signal = dict(topic='搬家', transition='follow', mode='keep', intent='story', narrating=True, open_event=True)
    state, _ = state.advance(['我家第一次搬家是在1995年。', '嗯。', text], lambda *_: json.dumps(signal))
    assert not state.questions


def test_same_name_is_an_identity_question_not_a_confirmed_link():
    state = Narrative(current='小林', topics={'小林': 'open'})
    turns = ['小林是我小学同桌。', '嗯。', '小林是我们厂新来的师傅。你能确定我说的是同一个人吗？']
    signal = dict(topic='小林', transition='follow', mode='keep', floor='yielded', intent='opinion', narrating=False,
                  open_event=False, participation='reply',
                  clarification=dict(quote=turns[-1], previous=turns[0], aspect='是否同一人'))
    state, decision = state.advance(turns, lambda *_: json.dumps(signal))
    assert decision.question_trace['clarification'] == 'deferred' and not decision.focus
    assert len(state.questions) == 1 and state.questions[0].target.endswith('”是否同一个人')


def test_user_owned_open_question_is_retained():
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    turns = ['我家第一次搬家是在1995年。', '嗯。', '我一直想弄清那次搬家为什么突然发生。']
    signal = dict(topic='搬家', transition='follow', mode='keep', floor='yielded', intent='story', narrating=False,
                  open_event=False, participation='reply', open_question={
                      'quote': turns[-1], 'target': '那次搬家突然发生的原因'})
    state, _ = state.advance(turns, lambda *_: json.dumps(signal))
    assert len(state.questions) == 1 and state.questions[0].origin == 'user'


def test_paused_conflict_waits_for_user_to_resume_and_explain():
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    turns = ['我家第一次搬家是在1995年。', '嗯。', '我家第一次搬家是在1998年。说到这儿我很难受，先别问，让我缓缓。']
    signal = dict(topic='搬家', transition='pause', mode='keep', floor='held', intent='listen', narrating=False,
                  open_event=False, participation='silent', clarification=dict(quote='我家第一次搬家是在1998年。',
                  previous=turns[0], aspect='年份'))
    state, decision = state.advance(turns, lambda *_: json.dumps(signal))
    assert decision.participation == 'wait' and not decision.focus and not state.pending
    assert decision.question_trace['clarification'] == 'deferred' and not clarification_sources(state)
    state = Narrative(**dict(NarrativeSnapshot.model_validate_json(NarrativeSnapshot(**asdict(state)).model_dump_json())))
    assert state.questions[0].target.endswith('的时间')
    turns.extend(['', '接着聊搬家吧，第一次是1995年，第二次才是1998年。'])
    signal.update(transition='resume', floor='yielded', participation='reply', clarification=None,
                  question_updates=[dict(index=0, action='answered', evidence=turns[-1])])
    state, decision = state.advance(turns, lambda *_: json.dumps(signal))
    assert not state.questions and not decision.focus and clarification_sources(state)[0]['content'] == turns[-1]


def test_repeated_corrections_acknowledge_only_the_latest_answer():
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    turns = ['我家第一次搬家是在1995年。', '嗯。', '我家第一次搬家是在1998年。']
    signal = dict(topic='搬家', transition='follow', mode='keep', floor='yielded', intent='story', narrating=False,
                  open_event=False, participation='reply', behaviors={'listen': 70, 'ask': 10})
    state, _ = state.advance(turns, lambda *_: json.dumps(signal))
    target = state.questions[0].target
    turns.extend(['第一次是哪年？', '第一次是1998年。'])
    state, _ = state.advance(turns, lambda *_: json.dumps(dict(signal, question_updates=[
        dict(index=0, action='answered', evidence=turns[-1])])))
    for correction in ['我又记错了，第一次搬家其实是1997年。', '翻了日记，再更正一下，第一次搬家是1996年。']:
        turns.extend(['明白了。', correction])
        signal.update(clarification_updates=[dict(target=target, action='corrected', evidence=correction)])
        state, decision = state.advance(turns, lambda *_: json.dumps(signal))
        assert decision.participation == 'reply' and decision.question_trace['clarification'] == 'acknowledged'
        assert not decision.focus and not state.questions
        assert [source['content'] for source in clarification_sources(state)] == [correction]


def test_year_conflict_never_interrupts_quiet_mode():
    state = Narrative(current='搬家', topics={'搬家': 'open'}, quiet=True)
    signal = dict(topic='搬家', transition='follow', mode='keep', floor='yielded', intent='story', narrating=True, open_event=True)
    state, decision = state.advance(['我家第一次搬家是在1995年。', '', '我家第一次搬家是在1998年。'], lambda *_: json.dumps(signal))
    assert decision.participation == 'silent' and not decision.focus
    assert state.questions[0].clarification


@pytest.mark.parametrize('ending', ['别问了。', '她说：“你想问些什么？”', '不要问年份。你想问些什么？'])
def test_closing_story_is_not_automatically_an_invitation(ending):
    state = Narrative(current='搬家', topics={'搬家': 'open'})
    signal = dict(topic='搬家', transition='close', mode='keep', floor='yielded', intent='interview',
                  narrating=False, open_event=False, participation='reply')
    state, decision = state.advance(['我家第一次搬家是在1995年。', '嗯。', '我家第一次搬家是在1998年。' + ending],
                                    lambda *_: json.dumps(signal))
    assert state.topics['搬家'] == 'closed' and not state.questions and not decision.focus


def step(state, topic, transition='follow', mode='keep', **changes):
    signal = dict(topic=topic, transition=transition, mode=mode, narrating=True, open_event=True, intent='story')
    signal.update(changes)
    return state.advance(['讲述'], lambda prompt, turns: json.dumps(signal))


def test_deferred_question_survives_silence_and_expires_after_answer():
    state, decision = step(Narrative(), '落水', mode='quiet', participation='silent', operation='offer', target='纽扣的来历')
    assert state.pending.target == '纽扣的来历' and not decision.focus
    state, decision = step(state, '落水', participation='ack', operation='release')
    assert decision.participation == 'silent' and state.pending
    answered, _ = step(state, '落水', operation='cancel')
    assert answered.pending is None
    _, decision = step(answered, '落水', mode='ask', operation='release')
    assert not decision.focus
    released, decision = step(state, '落水', mode='ask', operation='release')
    assert released.pending is None and '纽扣的来历' in released.guidance(decision, [])
    changed, _ = step(state, '学校', operation='keep')
    assert changed.pending is None


def test_interest_can_form_in_silence_but_invented_cue_cannot_replace_it():
    state, decision = step(Narrative(), '河边', mode='quiet', operation='offer', stimulus='讲述', target='原话')
    assert state.pending.stimulus == '讲述' and decision.participation == 'silent'
    updated, _ = step(state, '河边', operation='offer', stimulus='不存在的引文', target='猜测')
    assert updated.pending == state.pending


def test_writer_can_share_a_remembered_image_without_consuming_other_questions():
    image = '影子落在信封上'
    signal = dict(topic='信', transition='follow', mode='quiet', intent='story', narrating=True,
                  open_event=True, participation='silent', floor='held', operation='offer', preferences={'writing': 3},
                  candidates=[dict(stimulus=image, target='光影', goal='明暗对照', motive='writing', salience=4),
                              dict(stimulus='没寄', target='原因', goal='为何没寄', motive='fact', salience=5)])
    state, first = Narrative().advance([image + '，我没寄。'], lambda *_: json.dumps(signal))
    assert not first.focus and state.pending.stimulus == image
    state, reply = step(state, '信', mode='resume', operation='release', floor='yielded',
                        interests={'光影': 'active', '原因': 'active'}, preferences={'writing': 3},
                        behaviors={'share': 80, 'ask': 84})
    assert reply.behavior == 'share' and image in state.guidance(reply, [])
    assert [item.focus.target for item in state.interests] == ['原因']


def test_separate_interests_restore_resolve_and_expire():
    from dataclasses import asdict
    from src.apps.personal_agents import NarrativeSnapshot
    cues = [dict(stimulus='讲述', target=target, goal=target, motive=motive, salience=score)
            for target, motive, score in [('未寄原因', 'fact', 5), ('收信人', 'relationship', 4), ('当时心情', 'emotion', 3)]]
    state, _ = step(Narrative(), '信', mode='quiet', operation='offer', candidates=cues)
    saved = NarrativeSnapshot.model_validate(asdict(state)).model_dump_json()
    state = Narrative(**dict(NarrativeSnapshot.model_validate_json(saved)))
    assert len(state.interests) == 3
    state, _ = step(state, '信', operation='keep', interests={'未寄原因': 'answered', '当时心情': 'active'})
    assert state.pending.target == '当时心情' and state.deferred == 1
    state, _ = step(state, '信', operation='keep', interests={'当时心情': 'refused', '收信人': 'active'})
    assert [item.focus.target for item in state.interests] == ['收信人']
    for _ in range(6):
        state, _ = step(state, '信', operation='keep')
    assert not state.pending and not state.interests


def test_partial_cancel_preserves_other_active_interest_without_asking():
    cues = [dict(stimulus='讲述', target=target, goal=target, motive='fact', salience=5)
            for target in ('寄信人', '邮票')]
    state, _ = step(Narrative(), '信', operation='offer', candidates=cues)
    state, decision = step(state, '信', operation='cancel', interests={'寄信人': 'refused', '邮票': 'active'})
    assert state.pending.target == '邮票' and not decision.focus
    state, _ = step(state, '信', operation='cancel')
    assert not state.interests and not state.pending


def test_current_event_changes_close_competition_without_mutating_history():
    state = Narrative()
    def decide(kind, evidence='讲述'):
        return step(state, '信', operation='keep', floor='yielded',
                    relationship={'kind': kind, 'evidence': evidence},
                    behaviors={'listen': 76, 'share': 78, 'comfort': 74})[1]
    assert decide('pressure').behavior == 'listen'
    assert decide('pressure', '没有说过').behavior == 'share'
    apology = decide('apology')
    assert apology.behavior == 'comfort' and apology == decide('apology')
    assert set(apology.scores) == {'listen', 'share', 'comfort'}
    assert state.last_behavior is None


def test_paused_interests_restore_only_on_user_resume_after_save():
    from src.apps.personal_agents import NarrativeSnapshot
    state, _ = step(Narrative(), '信', operation='offer', target='邮票')
    state, _ = step(state, '旅行', operation='keep')
    assert not state.pending and state.parked[0].focus.target == '邮票'
    saved = NarrativeSnapshot.model_validate(asdict(state)).model_dump_json()
    state = Narrative(**dict(NarrativeSnapshot.model_validate_json(saved)))
    state, decision = step(state, '信', operation='release')
    assert not decision.focus and state.parked
    state, decision = step(state, '信', transition='resume', operation='release', interests={'邮票': 'active'})
    assert decision.focus.target == '邮票' and not state.parked


def test_refusal_survives_switch_and_reoffer():
    cue = dict(stimulus='讲述', target='寄信人', goal='确认身份', motive='fact', salience=5)
    state, _ = step(Narrative(), '信', operation='offer', candidates=[cue])
    state, _ = step(state, '旅行', operation='keep', interests={'寄信人': 'refused'})
    state, decision = step(state, '信', transition='resume', operation='offer', candidates=[cue])
    assert not state.pending and not state.parked and not decision.focus
    assert state.refused == {'信': ['寄信人']}


def test_competing_cues_respect_quiet_and_user_priority():
    from src.apps.decision_engine import select_cue
    text = '我攥着纽扣，哭了，还记得月牙划痕。'
    cues = [dict(stimulus=phrase, motive=motive, target=phrase, goal=goal, salience=score)
            for phrase, motive, goal, score in [('纽扣', 'fact', '来历', 3), ('哭了', 'emotion', '感受', 5),
                                               ('月牙划痕', 'writing', '记忆意象', 4)]]
    for cue in cues:
        assert select_cue(cues, {cue['motive']: 3}, text) == select_cue([cue], {}, text)
    cues[0]['explicit'] = True
    assert select_cue(cues, {'emotion': 3}, text).goal == '来历'
    assert select_cue(cues, {}, '没有这些原话') is None
    state, decision = step(Narrative(), '河边', mode='quiet', operation='offer',
                           candidates=[dict(cues[0], stimulus='讲述')], preferences={'fact': 3})
    assert state.pending.goal == '来历' and decision.participation == 'silent'


@pytest.mark.parametrize('action', ['comfort', 'listen', 'share', 'ask'])
def test_behavior_competes_before_consuming_focus(action):
    state, _ = step(Narrative(), '河边', operation='offer', target='纽扣来源', participation='wait')
    scores = dict(listen=40, comfort=40, share=40, ask=40)
    scores[action] = 90
    updated, decision = step(state, '河边', operation='release', behaviors=scores)
    assert decision.action == action
    assert bool(decision.focus) == (action == 'ask')
    assert bool(updated.pending) == (action != 'ask')
    assert (decision.participation == 'silent') == (action == 'listen')
    if action != 'ask':
        assert '纽扣来源' not in updated.guidance(decision, [])
        _, later = step(updated, '河边', intent='interview', operation='release')
        assert later.focus.target == '纽扣来源'


def test_behavior_preferences_cannot_override_user_instructions():
    scores = dict(comfort=80, ask=80, share=20, listen=20)
    for trait, expected in [('emotion', 'comfort'), ('fact', 'ask')]:
        _, decision = step(Narrative(), '河边', operation='keep', behaviors=scores, preferences={trait: 3})
        assert decision.action == expected
    _, quiet = step(Narrative(), '河边', mode='quiet', behaviors=scores)
    assert quiet.participation == 'silent'
    _, direct = step(Narrative(), '河边', intent='opinion', behaviors=scores)
    assert direct.action == 'opinion'


def test_character_state_and_pause_preserve_question():
    from src.apps.decision_engine import CharacterContext, choose_behavior
    scores = {'listen': 80, 'comfort': 90}
    assert choose_behavior(scores, {}, can_ask=False, character=CharacterContext()) == 'comfort'
    assert choose_behavior(scores, {}, can_ask=False, character=CharacterContext(anger=80, guard=70)) == 'listen'
    state, _ = step(Narrative(), '河边', operation='offer', target='纽扣', participation='wait')
    state, decision = step(state, '河边', participation='ack', behaviors=scores, operation='keep')
    assert decision.action == 'comfort' and state.pending
    state, decision = step(state, '河边', transition='pause', participation='wait', operation='keep')
    assert decision.participation == 'wait' and state.pending
    state, decision = step(state, '河边', transition='resume', operation='release', intent='interview')
    assert decision.focus.target == '纽扣' and not state.pending


def test_close_scores_change_with_anger_but_clear_preference_survives():
    from src.apps.decision_engine import CharacterContext
    signal = dict(topic='信', transition='follow', mode='resume', narrating=True, open_event=False,
                  intent='story', floor='yielded', participation='reply', operation='offer',
                  stimulus='揣回口袋', target='收信的原因', behaviors={'listen': 80, 'ask': 90})

    def replay(anger):
        return Narrative(quiet=True).advance(['我把信揣回口袋。'], lambda *_: json.dumps(signal),
                                            character=CharacterContext(anger=anger, trust=31, guard=63))

    calm, question = replay(2)
    guarded, listening = replay(34)
    assert question.behavior == 'ask' and question.focus.stimulus == '揣回口袋' and not calm.pending
    assert listening.turn_reason == 'character_listening' and guarded.pending == question.focus
    signal['behaviors']['listen'] = 60
    assert replay(85)[1].behavior == 'ask'
    signal['operation'] = 'cancel'
    assert replay(2)[1].behavior == 'listen'


def test_same_floor_allows_different_character_choices():
    from src.apps.decision_engine import CharacterContext
    signal = dict(topic='河边', transition='follow', mode='keep', narrating=False, open_event=False,
                  intent='story', floor='yielded', participation='wait', operation='keep',
                  behaviors={'listen': 80, 'comfort': 90, 'ask': 0, 'share': 0})
    def replay(anger):
        return Narrative().advance(['我现在很难受。'], lambda *_: json.dumps(signal),
                                   character=CharacterContext(anger=anger))[1]
    assert replay(0).turn_reason == 'comfort'
    restrained = replay(80)
    assert restrained.turn_reason == 'character_listening' and restrained.participation == 'silent'
    signal.update(mode='quiet', participation='reply')
    assert replay(0).turn_reason == 'silent_boundary'
    signal.update(mode='keep', floor='held')
    assert replay(0).turn_reason == replay(80).turn_reason == 'user_holding'
    signal.update(floor='uncertain')
    assert replay(0).turn_reason == 'floor_uncertain'


def test_deferred_interest_survives_restore_but_never_overrides_refusal():
    from dataclasses import asdict
    from src.apps.personal_agents import NarrativeSnapshot
    state, _ = step(Narrative(), '信', operation='offer', target='未寄的原因', participation='wait')
    for _ in range(4):
        state, decision = step(state, '信', operation='keep', floor='held', participation='wait')
        assert decision.participation == 'wait'
    restored = Narrative(**dict(NarrativeSnapshot.model_validate(asdict(state))))
    assert restored.deferred == 3 and not restored.last_behavior
    scores = {'listen': 82, 'ask': 76}
    done, decision = step(restored, '信', operation='release', behaviors=scores)
    assert decision.focus.target == '未寄的原因' and not done.pending and not done.deferred
    refused, decision = step(restored, '信', transition='block', operation='release', behaviors=scores)
    assert not refused.pending and not refused.deferred and not decision.focus


def test_close_competition_releases_restored_question_only_once():
    from src.apps.decision_engine import CharacterContext
    state, _ = step(Narrative(), '信', mode='quiet', operation='offer', target='收回信的原因', participation='wait')
    signal = dict(topic='信', transition='follow', mode='resume', intent='story', narrating=True,
                  floor='yielded', participation='reply', open_event=False, operation='release',
                  behaviors={'listen': 80, 'ask': 89})
    def advance(current):
        return current.advance(['现在可以说话了。'], lambda *_: json.dumps(signal),
                               character=CharacterContext(anger=34, trust=31, guard=63))

    state, first = advance(state)
    assert first.behavior == 'listen' and state.pending
    state, second = advance(state)
    assert second.behavior == 'listen' and state.pending
    state, third = advance(state)
    assert third.behavior == 'listen' and state.pending
    state, fourth = advance(state)
    assert fourth.focus.target == '收回信的原因' and not state.pending
    assert advance(state)[1].focus is None


def test_behavior_inertia_only_applies_to_close_same_topic_choices():
    state, _ = step(Narrative(), '信', behaviors={'share': 82, 'listen': 80})
    scores = {'share': 80, 'listen': 82}
    assert step(state, '信', behaviors=scores)[1].behavior == 'share'
    assert step(state, '河边', behaviors=scores)[1].behavior == 'listen'
    assert step(state, '信', behaviors={'share': 79, 'listen': 82})[1].behavior == 'listen'


def test_resuming_conversation_preserves_floor_and_topic_boundaries():
    state = Narrative(quiet=True, topics={'旧事': 'blocked'})
    state, decision = step(state, '信', mode='resume', floor='held', participation='wait')
    assert not state.quiet and decision.participation == 'wait'
    assert state.topics['旧事'] == 'blocked'
    state, decision = step(state, '信', floor='yielded', behaviors={'share': 5})
    assert decision.participation == 'reply' and decision.behavior == 'share'
    state, decision = step(Narrative(quiet=True), '信', mode='resume', floor='yielded', behaviors={'listen': 5})
    assert not state.quiet and decision.turn_reason == 'character_listening'


def test_association_tone_and_cooldown_survive_restore():
    from dataclasses import asdict
    from src.apps.decision_engine import CharacterContext
    from src.apps.personal_agents import NarrativeSnapshot
    memories = ['邮筒的影子落在信封上', '怀念那天窗边的阳光']
    links = [dict(kind='similar', evidence='树影落在纸上', echo=memory, tone=tone)
             for memory, tone in zip(memories, ['neutral', 'fond'])]
    signal = dict(topic='树影', transition='follow', mode='keep', intent='story', narrating=True,
                  open_event=False, floor='yielded', operation='keep', behaviors={'share': 90}, memory_links=links)

    def replay(state):
        return state.advance(['树影落在纸上'], lambda *_: json.dumps(signal),
                             character=CharacterContext(trust=60), memories=memories)

    state, decision = replay(Narrative())
    assert decision.association == memories[1]
    assert not state.cooldowns and state.pending_association
    saved = NarrativeSnapshot.model_validate(asdict(state)).model_dump_json()
    assert memories[1] not in saved
    state = Narrative(**dict(NarrativeSnapshot.model_validate_json(saved)))
    links[0]['tone'] = 'embarrassed'
    links[1]['echo'] = '窗边的阳光'
    for _ in range(3):
        state, decision = replay(state)
        assert decision.association == '窗边的阳光'
    used, _ = state.advance(['上一轮用户话题', '窗边的阳光', '树影落在纸上'], lambda *_: json.dumps(signal),
                            character=CharacterContext(trust=60), memories=memories)
    assert used.cooldowns
    assert not replay(used)[1].association
    for _ in range(4):
        used, _ = replay(used)
    assert replay(used)[1].association == '窗边的阳光'
    links[1]['tone'] = 'regret'
    assert not replay(state)[1].association
    links[1]['kind'] = 'same'
    assert replay(Narrative(**dict(NarrativeSnapshot.model_validate_json(saved))))[1].recalled == (memories[1],)


def test_optional_association_is_bounded_by_context_and_permission():
    from src.apps.decision_engine import CharacterContext
    link = dict(kind='similar', evidence='树影落在纸上', echo='邮筒的影子落在信封上')
    signal = dict(topic='树影', transition='follow', mode='keep', intent='story', narrating=True,
                  open_event=False, participation='reply', floor='yielded', operation='keep',
                  behaviors={'share': 90, 'listen': 60}, memory_links=[link])
    def replay(**traits):
        state, decision = Narrative().advance(['今天树影落在纸上。'], lambda *_: json.dumps(signal),
            character=CharacterContext(**traits), memories=['邮筒的影子落在信封上。某人的私事。'])
        assert not decision.recalled and '某人的私事' not in state.guidance(decision, [])
        return decision.association
    assert replay(trust=70) == link['echo']
    signal.update(operation='offer', candidates=[dict(stimulus='树影落在纸上', target='光影', goal='分享画面', motive='writing', salience=5)])
    assert replay(trust=70) == link['echo']
    link['evidence'] = '今天树影'
    assert not replay(trust=70)
    link['evidence'] = '树影落在纸上'
    assert not replay(guard=70) and not replay(anger=60) and not replay(trust=20)
    signal['mode'] = 'quiet'
    assert not replay()
    signal['mode'] = 'keep'
    link['echo'] = '凭空捏造的画面'
    assert not replay()


def test_blocked_memory_requires_reopening():
    state, _ = step(Narrative(), '信', transition='block')
    signal = dict(topic='信', mode='keep', intent='story', narrating=True, open_event=True,
                  memory_links=[dict(kind='same', evidence='那封信')])
    for transition in ('follow', 'resume'):
        state, decision = state.advance(['再聊那封信'], lambda *_: json.dumps(dict(signal, transition=transition)),
                                        memories=['历史信件'])
        assert decision.recalled == (('历史信件',) if transition == 'resume' else ())


def test_blocking_other_topic_keeps_new_interest():
    state, _ = step(Narrative(), '父亲', operation='offer', target='父亲的去向')
    signal = dict(topic='信', transition='follow', block_topic='父亲', mode='quiet', intent='story',
                  narrating=True, open_event=True, operation='offer', candidates=[dict(
                      stimulus='谁寄的', target='寄件人', goal='查明寄件人', motive='fact', salience=5)])
    state, _ = state.advance(['不说父亲了，我想弄清那封信是谁寄的。'], lambda *_: json.dumps(signal))
    assert state.topics['父亲'] == 'blocked' and not state.parked
    assert state.pending and state.pending.target == '寄件人'


def test_long_topic_history_preserves_boundaries_and_paused_work():
    from src.apps.personal_agents import NarrativeSnapshot
    state = Narrative(topics={'父亲': 'blocked', **{str(index): 'closed' for index in range(254)}})
    state, _ = step(state, '信', operation='offer', target='寄件人')
    state, _ = step(state, '旅行')
    saved = NarrativeSnapshot.model_validate(asdict(state)).model_dump_json()
    restored = Narrative(**dict(NarrativeSnapshot.model_validate_json(saved)))
    assert len(restored.topics) <= 256 and restored.topics['父亲'] == 'blocked'
    assert restored.topics['信'] == 'paused' and restored.parked[0].focus.target == '寄件人'
    assert restored.current == '旅行'


def test_more_than_256_blocked_topics_survive_restore():
    from src.apps.personal_agents import NarrativeSnapshot
    boundaries = {str(index): 'blocked' for index in range(257)}
    state, _ = step(Narrative(topics=boundaries), '旅行')
    saved = NarrativeSnapshot.model_validate(asdict(state)).model_dump_json()
    assert NarrativeSnapshot.model_validate_json(saved).topics == {**boundaries, '旅行': 'open'}


def test_association_checks_each_related_topic():
    from src.apps.decision_engine import CharacterContext
    state = Narrative(topics={'父亲': 'blocked'})
    link = dict(kind='similar', evidence='树影落在纸上', echo='邮筒的影子落在信封上')
    signal = dict(topic='树影', transition='follow', mode='keep', intent='story', narrating=True,
                  open_event=False, floor='yielded', operation='keep', behaviors={'share': 90}, memory_links=[link])
    for related in ([], ['父亲', '信'], ['信']):
        link['topics'] = related
        _, decision = state.advance(['树影落在纸上'], lambda *_: json.dumps(signal),
                                    character=CharacterContext(trust=60), memories=[link['echo']])
        assert decision.association == (link['echo'] if related == ['信'] else None)


def test_memory_links_require_current_evidence_and_matching_positions():
    signal = dict(topic='信', transition='follow', mode='keep', intent='story', narrating=True, open_event=True)
    def replay(links):
        return Narrative().advance(['上次那封信呢？'], lambda *_: json.dumps(dict(signal, memory_links=links)),
                                   memories=['邮筒的影子', '生日信'])[1].recalled
    same = dict(kind='same', evidence='上次那封信')
    assert replay([same, dict(kind='similar')]) == ('邮筒的影子',)
    assert not replay([same])
    assert not replay([dict(kind='same', evidence='去年那封'), dict(kind='new')])
    signal['transition'] = 'block'
    assert not replay([same, dict(kind='uncertain')])


def test_silent_appraisal_is_grounded_in_current_message():
    signal = dict(topic='写作', transition='follow', mode='quiet', narrating=False, open_event=False,
                  intent='listen', participation='silent', operation='keep',
                  relationship={'kind':'apology', 'evidence':'对不起'})
    state, decision = Narrative().advance(['对不起，刚才不该逼你。'], lambda *_: json.dumps(signal))
    assert decision.participation == 'silent' and decision.relationship.kind == 'apology'
    history = ['对不起，刚才不该逼你。', '', '我尊重你的决定。']
    _, stale = state.advance(history, lambda *_: json.dumps(signal))
    assert stale.relationship is None
    signal['relationship'] = {'kind':'respect', 'evidence':'我尊重你的决定'}
    _, current = state.advance(history, lambda *_: json.dumps(signal))
    assert current.relationship.kind == 'respect'


def test_specific_goal_survives_restore_and_unrelated_detail():
    from src.apps.personal_agents import NarrativeSnapshot
    state, _ = step(Narrative(), '落水', mode='quiet', operation='offer', target='纽扣',
                    motive='fact', goal='纽扣从哪里来')
    saved = NarrativeSnapshot(**asdict(state)).model_dump_json()
    restored = Narrative(**dict(NarrativeSnapshot.model_validate_json(saved)))
    restored, _ = step(restored, '落水', operation='keep', goal='纽扣的颜色')
    final, decision = step(restored, '落水', mode='ask', operation='release')
    assert not final.pending and decision.focus.motive == 'fact'
    assert '纽扣从哪里来' in final.guidance(decision, [])
    assert '纽扣的颜色' not in final.guidance(decision, [])


def test_temporary_opinion_does_not_end_quiet_mode():
    state, decision = step(Narrative(quiet=True), '河边', intent='opinion', participation='reply')
    assert decision.action == 'opinion' and decision.participation == 'reply'
    state, decision = step(state, '河边', participation='reply')
    assert state.quiet and decision.participation == 'silent'
    _, decision = step(state, '河边', intent='draft', participation='wait')
    assert decision.participation == 'wait'


def test_restore_after_long_detour_and_explicit_reopening():
    state, decision = step(Narrative(), '河边', block_topic='父子关系')
    assert decision.action == 'continue'
    for index in range(25):
        state, _ = step(state, '学校')
    restored = Narrative(**json.loads(json.dumps(asdict(state))))
    assert restored.topics == {'河边': 'paused', '学校': 'open', '父子关系': 'blocked'}
    resumed, decision = step(restored, '河边', 'resume')
    assert decision.action == 'continue'
    assert restored.topics['河边'] == 'paused'
    assert step(resumed, '父子关系')[1].action == 'listen'
    assert Narrative().topics == {}


def test_quiet_and_closed_are_independent():
    state, _ = step(Narrative(), '演出', mode='quiet')
    state, decision = step(state, '返程')
    assert decision.action == 'listen'
    state, decision = step(state, '返程', intent='draft')
    assert decision.action == 'draft' and state.quiet
    state, decision = step(state, '返程', 'close', 'ask')
    assert not state.quiet and decision.action == 'listen'
    assert step(state, '返程')[1].action == 'listen'
    assert step(state, '返程', 'resume')[1].action == 'continue'


def test_bad_classification_does_not_mutate_previous_state():
    state = Narrative({'旧事': 'blocked'})
    with pytest.raises(ValueError):
        step(state, '旧事', 'reset')
    assert state.topics == {'旧事': 'blocked'}


def test_pause_during_transition_applies_to_previous_story():
    state, _ = step(Narrative(), '河边', mode='quiet')
    state, decision = step(state, '学校', 'pause', block_topic=None, extra='ignored')
    assert state.topics == {'河边': 'paused', '学校': 'open'}
    assert state.quiet and decision.action == 'listen'
