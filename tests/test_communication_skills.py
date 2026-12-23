from types import SimpleNamespace

from src.apps.communication_skills import choose_communication
from src.apps.decision_engine import CharacterContext


def test_optional_slang_depends_on_context_and_recent_use():
    decision = SimpleNamespace(action='continue', intent='story', participation='reply')
    sample = SimpleNamespace(random=lambda: 0, choice=lambda choices: choices[0])

    def speak(text, mood='高兴', trust=85, recent=()):
        return choose_communication(decision, recent, mood, CharacterContext(trust=trust), text=text, rng=sample,
                                    personality='直爽爱接梗')

    joke = '吹个牛，我跑得比高铁快。'
    assert speak(joke).phrase == '吹牛吧'
    assert speak(joke, recent=[{'reply': '吹牛吧，你？'}]).phrase != '吹牛吧'
    assert '善意调侃' not in speak(joke, trust=35).skills
    assert not speak('别开玩笑，我真的很难受。').phrase
    assert speak('系统又把我的稿子吞了，气死我了。', '愤怒').phrase == '干，'
    assert not speak('气死我了，别说脏话。', '愤怒').phrase
    sample.random = lambda: 0.9
    assert not speak(joke).phrase


def test_personality_limits_survive_high_trust_and_strong_emotion():
    decision = SimpleNamespace(action='continue', intent='story', participation='reply')
    sample = SimpleNamespace(random=lambda: 0, choice=lambda choices: choices[0])

    def speak(personality, mood='愤怒', text='系统吞了稿子，气死我了。'):
        return choose_communication(decision, [], mood, CharacterContext(trust=95), text=text,
                                    personality=personality, rng=sample)

    assert speak('直爽').phrase == '干，'
    for personality in ('温和含蓄', '直爽但不说脏话', '', '直爽，禁止粗口'):
        assert not speak(personality).style.rough and speak(personality).phrase != '干，'
    assert '善意调侃' not in speak('直爽但不调侃', '高兴', '吹个牛，我比高铁快。').skills
    assert speak('直爽', '平静', '今天去爬山了。').phrase != speak('温和', '平静', '今天去爬山了。').phrase


def test_familiarity_does_not_override_boundaries():
    decision = SimpleNamespace(action='continue', intent='story', participation='reply')
    familiar = CharacterContext(trust=85)
    joke = '吹个牛，我跑得比高铁快。'
    assert '善意调侃' in choose_communication(decision, [], '高兴', familiar, text=joke).skills
    assert '善意调侃' not in choose_communication(decision, [], '高兴', CharacterContext(trust=85, guard=80), text=joke).skills
    for text in ('', '别拿我开涮。我可没在吹个牛，我真跑完了半马。', '朋友说：“吹个牛，我跑得比高铁还快。”我不知道怎么接。', '吹个牛，算了，别调侃我。'):
        result = choose_communication(decision, [], '高兴', familiar, text=text)
        assert '善意调侃' not in result.skills and not result.phrase
    assert not choose_communication(decision, [], '高兴', familiar, clarifying=True).skills
    decision.intent = 'listen'
    assert not choose_communication(decision, [], '高兴', familiar).skills


def test_recent_spoken_mood_and_short_ack_survive_silent_turn():
    decision = SimpleNamespace(action='continue', intent='story', participation='reply')
    recent = [{'reply': '嗯。', 'emotion': '平静'}, {'reply': '', 'emotion': '高兴'}]
    result = choose_communication(decision, recent, '高兴', CharacterContext(trust=85))
    assert result.mood == '平静'
    assert '简短附和' not in result.skills
    assert '善意调侃' not in result.skills
