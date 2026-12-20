from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Intention(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    motive: Literal['fact', 'emotion', 'relationship', 'writing'] | None = None
    goal: str | None = Field(default=None, min_length=1, max_length=120)
    stimulus: str | None = Field(default=None, min_length=1, max_length=80)


class Cue(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    stimulus: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=120)
    motive: Literal['fact', 'emotion', 'relationship', 'writing']
    salience: int = Field(strict=True, ge=1, le=5)
    explicit: bool = Field(default=False, strict=True)


def rank_cues(candidates, preferences, text):
    if not isinstance(candidates, list):
        return []
    weights = preferences if isinstance(preferences, dict) else {}
    ranked = []
    for item in candidates[:4]:
        try:
            cue = Cue.model_validate(item)
        except ValueError:
            continue
        if cue.stimulus not in text:
            continue
        weight = weights.get(cue.motive, 0)
        if type(weight) is not int or not 0 <= weight <= 3:
            weight = 0
        score = cue.salience + weight
        if cue.explicit or score >= 3:
            ranked.append(((cue.explicit, score, cue.salience), cue))
    return [cue for _, cue in sorted(ranked, key=lambda pair: pair[0], reverse=True)]


def select_cue(candidates, preferences, text):
    return next(iter(rank_cues(candidates, preferences, text)), None)


class Interest(BaseModel):
    focus: Intention
    priority: int = Field(default=3, ge=1, le=5)
    explicit: bool = False
    waited: int = Field(default=0, ge=0, le=3)
    idle: int = Field(default=0, ge=0, le=5)


def compete(interests, data, topic, text):
    preferences = data.get('preferences')
    weights = preferences if isinstance(preferences, dict) else {}
    updates = data.get('interests')
    updates = updates if isinstance(updates, dict) else {}
    pool = {}
    for item in interests:
        focus = item.focus
        status = updates.get(focus.target)
        if focus.topic != topic or status in ('answered', 'refused'):
            continue
        idle = 0 if status == 'active' else item.idle + 1
        if idle <= 5:
            pool[focus.target] = item.model_copy(update={'idle': idle})
    if data.get('operation') == 'offer':
        for cue in rank_cues(data.get('candidates'), preferences, text):
            if updates.get(cue.target) in ('answered', 'refused') or any(item.focus.goal == cue.goal for item in pool.values()):
                continue
            focus = Intention(topic=topic, **cue.model_dump(include={'target', 'goal', 'motive', 'stimulus'}))
            pool.setdefault(cue.target, Interest(focus=focus, priority=cue.salience, explicit=cue.explicit))

    def score(item):
        bias = weights.get(item.focus.motive, 0)
        bias = bias if type(bias) is int and 0 <= bias <= 3 else 0
        return (item.explicit, item.priority + bias + item.waited * .5 - item.idle, -item.idle, item.priority)

    return sorted(pool.values(), key=score, reverse=True)[:4]


class CharacterContext(BaseModel):
    anger: int = Field(default=0, ge=0, le=100)
    joy: int = Field(default=0, ge=0, le=100)
    trust: int = Field(default=45, ge=0, le=100)
    affection: int = Field(default=50, ge=0, le=100)
    guard: int = Field(default=40, ge=0, le=100)
    emotion: str | None = Field(default=None, max_length=80)
    feeling: str | None = Field(default=None, max_length=80)
    motivation: dict[str, str] = Field(default_factory=dict, max_length=3)


def resolve_floor(floor, participation, *, quiet, direct):
    if floor is None:
        return participation
    if floor not in ('held', 'uncertain', 'yielded'):
        raise ValueError('Invalid floor signal')
    if floor != 'yielded':
        return 'wait'
    if quiet and not direct:
        return 'silent'
    if participation == 'wait' or direct:
        return 'reply'
    return participation


def choose_behavior(scores, preferences, *, can_ask, character=None, deferred=0, previous=None,
                    event=None, trace=None):
    if not isinstance(scores, dict):
        return None
    weights = preferences if isinstance(preferences, dict) else {}
    options = {}
    for action in ('listen', 'comfort', 'share', 'ask'):
        fit = scores.get(action)
        if type(fit) is not int or not 1 <= fit <= 100 or (action == 'ask' and not can_ask):
            continue
        options[action] = float(fit)
    if not options:
        return 'listen'
    best = max(options.values())
    options = {action: score for action, score in options.items() if best - score <= 20}
    for action, trait in [('comfort', 'emotion'), ('share', 'writing'), ('ask', 'fact')]:
        bias = weights.get(trait, 0)
        if action in options and type(bias) is int and 0 <= bias <= 3:
            options[action] += 3.5 * bias
    if 'ask' in options:
        options['ask'] += min(9, deferred * 3)
    if character:
        caution = max(0, character.guard - 50, 50 - character.trust)
        anger = max(character.anger, 70 if character.emotion == '愤怒' else 0)
        if 'listen' in options:
            options['listen'] += min(10, caution / 3) + anger / 5.5
        if 'share' in options and caution < 15 and anger < 70:
            options['share'] += character.joy / 20 + max(0, min(character.trust, character.affection) - 50) / 10
    if event in ('pressure', 'test', 'promise_broken'):
        for action in ('ask', 'share'):
            if action in options:
                options[action] -= 6
    elif event in ('apology', 'respect') and 'comfort' in options:
        options['comfort'] += 5
    elif event in ('promise_kept', 'joy') and 'share' in options:
        options['share'] += 4
    if trace is not None:
        trace.update({action: round(score, 2) for action, score in options.items()})
    if previous in options and max(options.values()) - options[previous] < 3:
        return previous
    return max(options, key=options.get)


@dataclass(frozen=True)
class Outcome:
    participation: str
    pending: Intention | None = None
    execute: Intention | None = None


def arbitrate(*, participation: str, operation: Literal['keep', 'offer', 'release', 'cancel'],
              topic: str, eligible: bool, quiet: bool, direct: bool, previous: Intention | None,
              target: str = '', last_ack: bool = False, motive: str | None = None,
              goal: str | None = None, stimulus: str | None = None) -> Outcome:
    if operation not in ('keep', 'offer', 'release', 'cancel'):
        raise ValueError('Invalid intention operation')
    if participation == 'ack' and (quiet or last_ack):
        participation = 'silent'
    if quiet and not direct and participation == 'reply':
        participation = 'silent'
    pending = previous if previous and previous.topic == topic else None
    if not eligible or operation == 'cancel':
        return Outcome(participation)
    if operation == 'offer':
        pending = Intention(topic=topic, target=target, motive=motive or None, goal=goal or None,
                            stimulus=stimulus)
    if operation == 'release' and pending and not quiet and not direct and participation == 'reply':
        return Outcome('reply', execute=pending)
    return Outcome(participation, pending=pending)
