from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Intention(BaseModel):
    writing_gap: str | None = Field(default=None, min_length=1, max_length=120)
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    motive: Literal['fact', 'emotion', 'relationship', 'writing'] | None = None
    goal: str | None = Field(default=None, min_length=1, max_length=120)
    stimulus: str | None = Field(default=None, min_length=1, max_length=80)


class Cue(BaseModel):
    writing_gap: str | None = Field(default=None, min_length=1, max_length=120)
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    stimulus: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=120)
    motive: Literal['fact', 'emotion', 'relationship', 'writing']
    salience: int = Field(strict=True, ge=1, le=5)
    explicit: bool = Field(default=False, strict=True)


def rank_cues(candidates, preferences, text, *, temperament=None, trace=None):
    if not isinstance(candidates, list):
        return []
    weights = preferences if isinstance(preferences, dict) else {}
    ranked = []
    for item in candidates:
        record = {'result': 'invalid'}
        if trace is not None:
            trace.append(record)
        try:
            cue = Cue.model_validate(item)
        except ValueError:
            continue
        record.update(motive=cue.motive, salience=cue.salience, explicit=cue.explicit,
                      gap=bool(cue.writing_gap), result='ungrounded')
        if cue.stimulus not in text:
            continue
        weight = weights.get(cue.motive, 0)
        if type(weight) is not int or not 0 <= weight <= 3:
            weight = 0
        curiosity = 0
        if temperament and (cue.motive != 'writing' or cue.writing_gap):
            curiosity = max(0, temperament.curiosity - 50) / 40
        affinity = temperament.affinity(cue.motive) if temperament else 0
        score = cue.salience + weight + curiosity + affinity
        record.update(affinity=affinity, admission_score=score)
        record.update(preference=weight, curiosity=curiosity, result='below_threshold')
        if cue.explicit or score >= 3:
            record['result'] = 'admitted'
            ranked.append(((cue.explicit, score, cue.salience), cue))
    return [cue for _, cue in sorted(ranked, key=lambda pair: pair[0], reverse=True)]


def select_cue(candidates, preferences, text):
    return next(iter(rank_cues(candidates, preferences, text)), None)


class WritingProject(BaseModel):
    chat_start: int = Field(default=0, ge=0)
    goal: str = Field(min_length=1, max_length=4000)
    paused: bool = False
    sources: dict[int, str] = Field(default_factory=dict, max_length=2000)

    def verified(self, turns):
        return self.model_copy(update={'sources': {
            index: quote for index, quote in self.sources.items()
            if 0 <= index < len(turns) // 2 and quote.strip() and quote in turns[index * 2]
        }})

    @staticmethod
    def update_from_turn(project, signal, turns, *, blocked, history_start=0):
        if not isinstance(signal, dict):
            return project
        evidence = signal.get('evidence')
        action = signal.get('action')
        if isinstance(evidence, str) and evidence.strip() and evidence in turns[-1]:
            if action == 'end':
                return None
            if (action == 'start' and not project) or (action == 'replace' and project):
                sources = {}
                include = signal.get('include')
                if not project and not blocked and isinstance(include, list):
                    current = len(turns) // 2
                    for excerpt in include:
                        if not isinstance(excerpt, str) or not excerpt.strip():
                            continue
                        for index in range(current - 1, max(history_start, current - 8) - 1, -1):
                            if excerpt in turns[index * 2]:
                                sources[index] = excerpt.strip()
                                break
                project = WritingProject(goal=evidence, sources=sources, chat_start=len(turns) // 2 if project else history_start)
            elif project and action in ('pause', 'resume'):
                project = project.model_copy(update={'paused': action == 'pause', 'chat_start': len(turns) // 2})
        if not project:
            return None
        sources = {str(index): quote for index, quote in project.sources.items()}
        remove = signal.get('remove')
        if isinstance(remove, list):
            for index in remove:
                if type(index) in (int, str):
                    sources.pop(str(index), None)
        removed = len(sources) != len(project.sources)
        sources = {int(index): quote for index, quote in sources.items()}
        if removed:
            project = project.model_copy(update={'chat_start': len(turns) // 2 + 1})
        quote = signal.get('quote')
        if (not blocked and not project.paused and isinstance(quote, str)
                and quote.strip() and quote in turns[-1]):
            sources[len(turns) // 2] = quote.strip()
        return project.model_copy(update={'sources': sources})


class Temperament(BaseModel):
    sensitivity: int = Field(strict=True, ge=0, le=100)
    tolerance: int = Field(strict=True, ge=0, le=100)
    curiosity: int = Field(strict=True, ge=0, le=100)
    analytical: int = Field(default=50, strict=True, ge=0, le=100)
    empathy: int = Field(default=50, strict=True, ge=0, le=100)
    sociability: int = Field(default=50, strict=True, ge=0, le=100)
    playfulness: int = Field(default=50, strict=True, ge=0, le=100)
    expressiveness: int = Field(default=50, strict=True, ge=0, le=100)
    restraint: int = Field(default=50, strict=True, ge=0, le=100)

    def affinity(self, motive):
        trait = {'fact': self.analytical, 'emotion': self.empathy, 'relationship': self.sociability}
        return (trait.get(motive, 50) - 50) / 40

    def initiative(self):
        return (self.curiosity - self.restraint) / 10 + (self.expressiveness - 50) / 20


class OpenQuestion(BaseModel):
    clarification: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    origin: Literal['user', 'character']
    turn: int = Field(ge=0, strict=True)
    topic: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=4000)
    corrections: dict[int, str] = Field(default_factory=dict, exclude_if=lambda value: not value)

    def grounded(self, turns):
        return (self.turn < len(turns) // 2 and bool(self.quote.strip()) and self.quote in turns[2 * self.turn]
                and all(self.turn < turn < len(turns) // 2 and quote.strip() and quote in turns[2 * turn]
                        for turn, quote in self.corrections.items()))


class ClarificationAnswer(OpenQuestion):
    answer_turn: int = Field(ge=0, strict=True)
    answer: str = Field(min_length=1, max_length=4000)

    def grounded(self, turns):
        return (self.clarification and self.origin == 'character' and super().grounded(turns)
                and max([self.turn, *self.corrections]) < self.answer_turn < len(turns) // 2
                and bool(self.answer.strip()) and self.answer in turns[2 * self.answer_turn])


class Interest(BaseModel):
    focus: Intention
    priority: int = Field(default=3, ge=1, le=5)
    explicit: bool = False
    waited: int = Field(default=0, ge=0, le=3)
    idle: int = Field(default=0, ge=0, le=8)


def compete(interests, data, topic, text, *, temperament=None, trace=None):
    preferences = data.get('preferences')
    weights = preferences if isinstance(preferences, dict) else {}
    updates = data.get('interests')
    updates = updates if isinstance(updates, dict) else {}
    pool = {}
    for item in interests:
        focus = item.focus
        status = updates.get(focus.target)
        if focus.topic != topic or status in ('answered', 'refused', 'corrected'):
            continue
        idle = 0 if status == 'active' else item.idle + 1
        persistence = 5
        if temperament and (focus.motive != 'writing' or focus.writing_gap):
            persistence += round((temperament.curiosity - 50) * .06)
        if idle <= persistence:
            pool[focus.target] = item.model_copy(update={'idle': idle})
    if data.get('operation') == 'offer':
        for cue in rank_cues(data.get('candidates'), preferences, text, temperament=temperament, trace=trace):
            if updates.get(cue.target) in ('answered', 'refused', 'corrected'):
                continue
            if cue.target in pool:
                previous = pool[cue.target]
                pool[cue.target] = previous.model_copy(update={'idle': 0, 'focus': previous.focus.model_copy(
                    update={'stimulus': cue.stimulus})})
                continue
            if any(item.focus.goal == cue.goal for item in pool.values()):
                continue
            focus = Intention(topic=topic, writing_gap=cue.writing_gap if cue.motive == 'writing' else None,
                              **cue.model_dump(include={'target', 'goal', 'motive', 'stimulus'}))
            pool.setdefault(cue.target, Interest(focus=focus, priority=cue.salience, explicit=cue.explicit))

    def score(item):
        bias = weights.get(item.focus.motive, 0)
        bias = bias if type(bias) is int and 0 <= bias <= 3 else 0
        affinity = temperament.affinity(item.focus.motive) if temperament else 0
        return (not item.idle, item.explicit, item.priority + bias + affinity + item.waited * .5 - item.idle, -item.idle, item.priority)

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
                    event=None, trace=None, temperament=None, ask_trait='fact', details=None):
    if not isinstance(scores, dict):
        return None
    weights = preferences if isinstance(preferences, dict) else {}
    options = {}
    for action in ('listen', 'comfort', 'share', 'ask'):
        fit = scores.get(action)
        if details is not None:
            details[action] = {'raw': fit if type(fit) is int and 0 <= fit <= 100 else None,
                               'result': 'no_target' if action == 'ask' and not can_ask else 'disabled'}
        if type(fit) is not int or not 1 <= fit <= 100 or (action == 'ask' and not can_ask):
            continue
        options[action] = float(fit)
    if not options:
        return 'listen'
    best = max(options.values())
    if details is not None:
        for action in options:
            details[action]['result'] = 'outside_window'
    options = {action: score for action, score in options.items() if best - score <= 20}
    for action, trait in [('comfort', 'emotion'), ('share', 'writing'), ('ask', ask_trait)]:
        bias = weights.get(trait, 0)
        if action in options and type(bias) is int and 0 <= bias <= 3:
            options[action] += 3.5 * bias
    if 'ask' in options:
        options['ask'] += min(9, deferred * 3)
        if temperament:
            options['ask'] += temperament.initiative()
    if details is not None:
        for action, score in options.items():
            details[action].update(result='eligible', personality=round(score - scores[action] - (min(9, deferred * 3) if action == 'ask' else 0), 2),
                                   deferred=min(9, deferred * 3) if action == 'ask' else 0)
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
                options[action] -= 6 if not temperament else 3 + temperament.sensitivity * .06
    elif event in ('apology', 'respect') and 'comfort' in options:
        options['comfort'] += 5 if not temperament else 2 + temperament.tolerance * .06
    elif event in ('promise_kept', 'joy') and 'share' in options:
        options['share'] += 4
    if trace is not None:
        trace.update({action: round(score, 2) for action, score in options.items()})
    if details is not None:
        for action, score in options.items():
            details[action].update(final=round(score, 2), state_event=round(score - scores[action]
                - details[action]['personality'] - details[action]['deferred'], 2))
    winner = max(options, key=options.get)
    if previous in options and options[winner] - options[previous] < 3:
        winner = previous
    if details is not None:
        details[winner]['result'] = 'selected'
    return winner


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
