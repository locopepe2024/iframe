import random
import re
from dataclasses import dataclass


MOODS = ('平静', '高兴', '悲伤', '愤怒', '害怕', '厌恶', '惊讶')

REACTIONS = {
    '平静': '轻轻接住一个细节，不刻意放大戏剧性',
    '高兴': '用轻快的口吻回应转折，不拿别人的窘境取乐',
    '悲伤': '把语气放轻，给对方留点空间，不急着安慰',
    '愤怒': '短一些，收住自己的火气，不评判对方',
    '害怕': '语气放缓，不渲染风险',
    '厌恶': '平实克制，不把自己的反感投射给对方',
    '惊讶': '直接流露一瞬间的意外，不复述事情经过',
}


@dataclass(frozen=True)
class SpeechStyle:
    rough: bool = False
    teasing: bool = True
    intensity: str = '自然'
    particles: tuple[str, ...] = ('嗯哼', '噢', '哎')


def speech_style(personality):
    description = personality or ''
    gentle = any(word in description for word in ('温和', '含蓄', '内敛', '克制'))
    lively = not gentle and any(word in description for word in ('直爽', '豪爽', '爱接梗'))
    rough = (lively or '允许粗口' in description) and not re.search(
        r'(?:不|别|禁|避免|拒绝|少).{0,5}(?:粗口|脏话)', description)
    teasing = not re.search(r'(?:不|别|禁|避免|拒绝).{0,5}(?:调侃|接梗|开玩笑)', description)
    if gentle:
        return SpeechStyle(rough, teasing, '轻声含蓄，先关注对方在意的细节，玩笑点到为止', ('嗯', '噢', '啊'))
    if lively:
        return SpeechStyle(rough, teasing, '直爽利落，先说第一反应，少铺垫', ('嘿', '哎哟', '嚯'))
    return SpeechStyle(rough, teasing)


@dataclass(frozen=True)
class Communication:
    mood: str
    skills: tuple[str, ...] = ()
    phrase: str = ''
    style: SpeechStyle = SpeechStyle()

    def guidance(self):
        tone = f'你的上一刻情绪是{self.mood}，可以随这句话改变。心情可以影响你注意到的细节和语气，不能当作对方的感受或事实。'
        tone += '用户划定界限时照做；除非历史明确显示你说过，否则别承认自己刚才开过玩笑或说错了话。'
        if not self.skills:
            return tone + '直接完成本轮任务，不加评价或调侃。需要澄清时只核对已有说法，不猜冲突原因，不预设改期或记错。'
        tone += '表达习惯：' + self.style.intensity + '。' + REACTIONS[self.mood] + '。'
        if not self.style.rough:
            tone += '不用粗口，也不用“破系统”这类骂法。'
        if not self.style.teasing:
            tone += '不调侃，别人开玩笑也只轻轻接住。'
        if '说自己的感受' in self.skills:
            tone += '问感受时，挑一个让你有反应的瞬间，直接说当时听到它的感觉。别先给整件事下评语，也别从头复述。'
        if self.phrase:
            tone += f'可选口语「{self.phrase}」，合乎性格、顺口才用一次。感叹词别硬塞句尾。吐槽只针对事情，没请你出主意就不列解决步骤。玩笑只接对方明确的玩笑，别质疑真实经历。'
        else:
            tone += '不用粗口或质疑对方真假的玩笑。'
        return (tone + '按性格和刚才的话，从这些技巧中最多选一个，也可以不用：' + '、'.join(self.skills)
                + '。附和只表示听到了。赞同要有自己的理由，称赞只针对明确做过的事，别讨好。'
                '不确定或严肃时不调侃。不把技巧名称说出来。')


def choose_communication(decision, recent, initial, character=None, *, clarifying=False, text='', rng=random,
                         personality=''):
    style = speech_style(personality)
    previous = next((turn for turn in reversed(recent) if turn.get('reply')), {})
    mood = previous.get('emotion') or initial
    if mood not in MOODS:
        mood = '平静'
    light = getattr(decision, 'turn_reason', '') == 'light_reply'
    if (clarifying or decision.participation != 'reply' or decision.intent in ('listen', 'draft')
            or (not light and decision.action not in ('continue', 'opinion', 'comfort'))):
        return Communication(mood, style=style)
    familiar = (getattr(character, 'trust', 0) >= 70 and getattr(character, 'anger', 0) < 30
                and getattr(character, 'guard', 40) < 65)
    serious = re.search(r'别逗|别闹|别开玩笑|不开玩笑|没开玩笑|别调侃|别骂|别说脏话|认真|难受|害怕|去世|生病|住院|受伤|崩溃|想哭|痛苦'
                        r'|(?:别|不要|不许|不是|没|不想).{0,8}(?:开涮|调侃|开玩笑|吹牛|吹个牛|逗|吐槽|粗口)', text)
    quoted = re.search(r'[“”「」『』"]|(?:说|问|回|写)[：:]', text)
    joking = re.match(r'^(?:哈哈+[，, ]*)?(?:我(?:来|先)?|跟你)?(?:开个玩笑|吹个牛|逗你玩|调侃我)(?:[，,。！!～~\s]|$)', text.strip())
    if decision.action == 'opinion':
        options = ['说自己的感受', '有依据地赞同', '坦率表达不同看法']
    elif decision.action == 'comfort':
        options = ['共情', '鼓励']
    else:
        options = ['自然反应', '简短附和']
        if mood == '高兴':
            options.extend(['具体称赞', '共鸣'])
            if style.teasing and familiar and joking and not serious and not quoted:
                options.append('善意调侃')
        elif mood in ('悲伤', '害怕'):
            options = ['自然反应', '共情']
        elif mood in ('愤怒', '厌恶'):
            options = ['自然反应']
        if len(previous.get('reply', '')) <= 8 and previous:
            options = [skill for skill in options if skill != '简短附和']
    phrases = ()
    if text and not serious and not quoted and decision.action != 'comfort':
        if '善意调侃' in options:
            phrases = ('吹牛吧', '哟', '瞧把你得意的') if style.rough else ('哎呀', '哈哈', '好家伙')
        elif familiar and mood in ('愤怒', '厌恶') and re.search(r'气死我了|太扯了|真扯淡|太离谱了', text):
            options.append('一起吐槽这件事')
            phrases = ('干，', '这也太扯淡了', '真够呛') if style.rough else ('唉', '真够呛')
        elif '简短附和' in options:
            phrases = style.particles
        elif mood == '惊讶' and '自然反应' in options:
            phrases = ('嚯', '哎哟', '哇')
    replies = [turn.get('reply') or '' for turn in recent[-8:]]
    available = [phrase for phrase in phrases if not any(phrase in reply for reply in replies)]
    phrase = rng.choice(available) if available and rng.random() < 0.3 else ''
    return Communication(mood, tuple(options), phrase, style)
