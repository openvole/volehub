"""Profanity wordlists for the guardian pass (kid-channel safety).

Deliberately moderate, not exhaustive — the point is what a parent bleeps on a
children's gaming channel, not a full moderation suite. Terms are matched as
whole normalized tokens (casefold, surrounding punctuation stripped), so list
spelling variants explicitly instead of relying on fuzzy matching. Multiword
phrases are allowed (matched as token n-grams, longest first). Extend per
channel with guardian.py --extra-words (one term per line).

NOTE on diacritics: variants are listed explicitly (e.g. both "oç" and "oc")
rather than ASCII-folded automatically — folding would collide across languages
(TR "göt" → "got" would false-positive on English "got").
"""

PROFANITY_EN = {
    # strong
    "fuck", "fucking", "fucked", "fucker", "fuckin", "motherfucker", "motherfucking",
    "shit", "shitty", "bullshit", "shits",
    "bitch", "bitches", "bitchy",
    "asshole", "assholes", "jackass", "dumbass", "badass",
    "bastard", "bastards",
    "dick", "dickhead", "cock", "pussy", "prick",
    "douche", "douchebag",
    "slut", "whore",
    "piss", "pissed",
    "nigger", "nigga", "faggot", "fag",
    "retard", "retarded",
    "cunt",
    # mild — the ones a kid-channel parent still bleeps
    "damn", "dammit", "goddamn", "goddammit", "crap", "crappy",
    # phrases
    "god damn", "son of a bitch", "what the fuck", "what the hell", "piece of shit",
}

PROFANITY_TR = {
    "amk", "aq", "mk", "amına", "amina", "amına koyayım", "amina koyayim",
    "sik", "siktir", "sikeyim", "sikerim", "sikik", "hassiktir", "sg",
    "orospu", "orospu çocuğu", "orospu cocugu",
    "piç", "pic", "piçler",
    "yavşak", "yavsak",
    "oç", "oc",
    "göt", "götveren",
    "amcık", "amcik",
    "pezevenk", "kahpe", "ibne",
    "bok", "boktan", "ananı", "anani", "ananısikeyim",
    "gerizekalı", "gerizekali", "mal mısın", "mal misin",
    "taşşak", "tassak", "taşak", "tasak",
}

LISTS = {"en": PROFANITY_EN, "tr": PROFANITY_TR}
