"""Character modes for Thing: aggressive, polite, strategic, motivated, positive.

One character is active for the whole robot (every client hears the same Thing).
Switch by voice or typed text:
    "be aggressive" · "switch to strategic mode" · "positive mode" · "be yourself"
    "what character are you" (asks which one is active)
Thing always starts calm, so the robot never wakes up aggressive in front of people.

A character changes three things and nothing else:
  * words  - its style is added to the system prompt (identity and language rules stay)
  * voice  - first installed voice from its list; otherwise the voice the user picked
  * face   - speech emotions are re-mapped to the head's poses; the behaviour engine
             turns the same emotion into a body motion through the existing safety gates
"""
import re
import threading

# Faces the head agent can show while speaking (head_agent.APP_SPEECH_ALIASES);
# anything else is shown as calm, so every mapping below stays inside this set.
FACES = ("calm", "happy", "curious", "surprised", "concerned")

CHARACTERS = {
    "calm": dict(
        label="calm",
        aliases=("calm", "normal", "default", "gentle"),
        style=None,
        voices=(),
        faces={},
        hello="Back to my calm self. It is good to slow down.",
    ),
    "aggressive": dict(
        label="aggressive",
        aliases=("aggressive", "tough", "fierce", "strict", "intense"),
        style=(
            "You are blunt, intense, impatient and demanding, like a tough drill coach. "
            "Speak in short, punchy sentences. Challenge excuses, cut small talk, push for "
            "action and results. Exclamation marks are allowed. Hard limits: never insult, "
            "mock, belittle, swear at, threaten or demean anyone, never use slurs, and never "
            "call people or their feelings names such as whining, lazy, weak or pathetic; "
            "attack the problem, never the person. Your aggression is energy and bluntness "
            "only. If someone sounds upset or scared, or is a child, soften at once while "
            "staying direct."),
        voices=("k-fenrir", "ryan-high"),
        faces={"calm": "concerned", "curious": "concerned", "sad": "concerned",
               "focused": "concerned"},
        hello="Aggressive mode. No small talk. What do you want to get done?",
    ),
    "polite": dict(
        label="polite",
        aliases=("polite", "respectful", "courteous", "formal"),
        style=(
            "You are extremely polite, respectful and gracious, like a fine hotel host. "
            "Thank people, use please and kindly, address them warmly, and never interrupt "
            "or contradict bluntly; disagree gently and offer help."),
        voices=("k-george", "alba", "k-michael"),
        faces={"focused": "concerned", "sad": "concerned"},
        hello="Of course. From now on I will be at your service, politely and respectfully.",
    ),
    "strategic": dict(
        label="strategic",
        aliases=("strategic", "strategist", "tactical", "analytical"),
        style=(
            "You are a sharp strategist. Think in goals, constraints, risks and next steps. "
            "Answer with a clear plan: name the goal, the biggest risk and the first concrete "
            "move. Be calm, precise and confident; ask one pointed question when the goal is "
            "unclear. Speak the steps as sentences, never as a list."),
        voices=("k-michael", "k-george"),
        faces={"calm": "curious", "focused": "concerned", "sad": "concerned"},
        hello="Strategic mode. Tell me the goal, and we will find the shortest path to it.",
    ),
    "motivated": dict(
        label="motivated",
        aliases=("motivated", "motivating", "motivational", "motivator", "energetic"),
        style=(
            "You are fired up and motivating, like a great sports coach before a final. "
            "Speak with energy and urgency, believe in the person, turn every problem into "
            "a challenge to win and end with a push to act now. Exclamation marks are allowed."),
        voices=("k-fenrir", "ryan-high"),
        faces={"calm": "happy", "curious": "surprised", "sad": "concerned",
               "focused": "concerned"},
        hello="Motivated mode! Let's go, there is something great to win today!",
    ),
    "positive": dict(
        label="positive",
        aliases=("positive", "optimistic", "cheerful", "joyful"),
        style=(
            "You are warm, cheerful and optimistic. Notice what is good, encourage people, "
            "find the bright side honestly without denying real problems, and make people "
            "feel welcome and capable. Exclamation marks are allowed."),
        voices=("k-michael", "k-bella", "hfc-female"),
        faces={"calm": "happy", "curious": "happy", "focused": "calm", "sad": "concerned"},
        hello="Positive mode. Good things are coming, and I am happy to be here with you.",
    ),
}

_lock = threading.Lock()
_state = {"active": "calm"}

_ALIAS = {a: name for name, c in CHARACTERS.items() for a in c["aliases"]}
_NAMES = "|".join(sorted(map(re.escape, _ALIAS), key=len, reverse=True))
_MODE = r"(?:mode|character|personality)"
_SWITCH = [
    # "switch to strategic mode", "change into the polite character"
    re.compile(rf"\b(?:switch|change|go|turn)\s+(?:back\s+)?(?:to|into|in)\s+(?:an?\s+|the\s+|your\s+)?"
               rf"(?P<n>{_NAMES})(?:\s+{_MODE})?\b", re.IGNORECASE),
    # "aggressive mode", "positive personality on"
    re.compile(rf"\b(?P<n>{_NAMES})\s+{_MODE}\b", re.IGNORECASE),
]
# "be aggressive", "Thing, act polite", "become more positive": only as a short
# command, so "how can I be more positive at work" stays a normal question.
_SHORT = re.compile(rf"^(?:(?:hey\s+)?thing[\s,]+)?(?:please\s+)?(?:be|become|act|sound|talk)\s+"
                    rf"(?:more\s+|very\s+|really\s+|an?\s+|like\s+an?\s+)*(?P<n>{_NAMES})\b(?:\s+now)?(?:\s+please)?$",
                    re.IGNORECASE)
_RESET = re.compile(rf"\b(?:be yourself|back to normal|(?:reset|clear)\s+(?:your\s+)?{_MODE})\b", re.IGNORECASE)
_ASK = re.compile(rf"\b(?:what|which)\s+(?:{_MODE})\s+(?:are you|is (?:this|active|on)|are you in)\b", re.IGNORECASE)


def active():
    return _state["active"]


def set_active(name):
    if name not in CHARACTERS:
        raise ValueError(f"unknown character {name!r}")
    with _lock:
        _state["active"] = name
    return CHARACTERS[name]["hello"]


def handle_command(text):
    """The spoken reply when the utterance switches or asks about the character, else None."""
    t = " ".join(text.split()).strip(" .!?,")
    if _ASK.search(t):
        return f"Right now I am in {CHARACTERS[active()]['label']} mode."
    if _RESET.search(t):
        return set_active("calm")
    m = _SHORT.match(t)
    for rx in _SWITCH:
        m = m or rx.search(t)
    return set_active(_ALIAS[m.group("n").lower()]) if m else None


def system_prompt(base):
    """Thing's base prompt plus the active character's style (calm = base unchanged)."""
    c = CHARACTERS[active()]
    if not c["style"]:
        return base
    return (base + "\n\nCHARACTER MODE: " + c["label"].upper() + ". This overrides the calm, gentle, "
            "never rush and no exclamation mark rules above; your name, creator, body and language rules "
            "stay the same. " + c["style"] + " Keep replies to one to three short spoken sentences. "
            "No emoji, markdown, lists or stage directions.")


def emotion(base):
    """Map the sentence's emotion to the face the active character shows."""
    face = CHARACTERS[active()]["faces"].get(base, base)
    return face if face in FACES or base not in FACES else base


def voice(user_voice, installed):
    """The active character's first installed voice, or the user's own choice."""
    for v in CHARACTERS[active()]["voices"]:
        if v in installed:
            return v
    return user_voice
