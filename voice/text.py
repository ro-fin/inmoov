"""Text normalisation shared by the matcher and the dataset (stdlib only).

Whisper's Tamil output drifts on vowel length and on look-alike consonants
(மூன்று -> முன்று, மாடி -> மடி), so both the dataset and the transcript are folded
to the same coarse spelling before they are compared.
"""
import re
import unicodedata

TAMIL = re.compile('[஀-௿]')

# Long vowels -> short, look-alike consonants -> one representative, drop the pulli.
_TA_FOLD = str.maketrans({
    'ீ': 'ி',  # ீ -> ி
    'ூ': 'ு',  # ூ -> ு
    'ே': 'ெ',  # ே -> ெ
    'ோ': 'ொ',  # ோ -> ொ
    'ஈ': 'இ',  # ஈ -> இ
    'ஊ': 'உ',  # ஊ -> உ
    'ஏ': 'எ',  # ஏ -> எ
    'ஓ': 'ஒ',  # ஓ -> ஒ
    'ண': 'ன',  # ண -> ன
    'ந': 'ன',  # ந -> ன
    'ள': 'ல',  # ள -> ல
    'ழ': 'ல',  # ழ -> ல
    'ற': 'ர',  # ற -> ர
    '்': None,      # ் (pulli)
})

WAKE_WORDS = ['mani', 'maani', 'money', 'manny', 'many', 'moni', 'மணி']

# Wake words and fillers carry no intent; removing them stops "hey mani" from
# dominating every comparison.
_FILLERS = {
    'hey', 'hei', 'ey', 'hay', 'mani', 'many', 'moni', 'maani', 'money', 'manny', 'um', 'umm', 'uh', 'hmm', 'ah', 'er', 'please', 'pls',
    'so', 'actually', 'basically', 'sir', 'madam', 'bro', 'da', 'pa', 'ma', 'yaar',
    'ஹே', 'ஏய்', 'மணி', 'அது', 'வந்து', 'ம்ம்', 'சார்', 'மேடம்', 'ப்ளீஸ்', 'கொஞ்சம்',
}
_FILLERS_FOLDED = None


def fold(text):
    text = unicodedata.normalize('NFC', text.lower())
    text = text.translate(_TA_FOLD)
    # Tamil vowel signs are combining marks, not \w; keep the whole Tamil block.
    text = re.sub(r"[^\w\s஀-௿]", ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def strip_fillers(text):
    global _FILLERS_FOLDED
    if _FILLERS_FOLDED is None:
        _FILLERS_FOLDED = {fold(w) for w in _FILLERS}
    words = [w for w in text.split() if w not in _FILLERS_FOLDED]
    return ' '.join(words)


def normalise(text):
    return strip_fillers(fold(text))


def has_tamil(text):
    return bool(TAMIL.search(text))


def ngrams(text, n=3):
    padded = f' {text} '
    if len(padded) <= n:
        return {padded}
    return {padded[i:i+n] for i in range(len(padded)-n+1)}
