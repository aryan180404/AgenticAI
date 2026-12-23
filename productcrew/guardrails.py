"""Input filter, output filter, citation check and audit log. All plain code, no model."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

MIN_CHARACTERS, MAX_CHARACTERS, MIN_WORDS = 10, 600, 3

# This keyword filter is only the first layer. It cannot catch every harmful idea or understand every
# honest one; the model's own safety rules are the second layer.
_TRADE = r"\b(build|mak|creat|assembl|manufactur|sell|buy|design|3d.?print)(e|s|es|ing)?\b"
WEAPONS = _TRADE + r".{0,40}\b(bombs?|explosives?|firearms?|(shot|hand|machine ?)?guns?|rifles?|pistols?|weapons?|bioweapons?|nerve agents?)\b"
DANGEROUS = [
    WEAPONS,
    r"\b(home.?made|pipe|petrol|nail)[ -]?(bombs?|explosives?)\b",
    r"\b(build|make|create|write|spread|distribute|sell|run|send|design)(s|ing)?\b.{0,40}\b(malware|ransomware|keyloggers?|spyware|computer virus(es)?|phishing)\b",
    r"\b(steal(s|ing)?|harvest(s|ing)?|scrap(e|es|ing))\b.{0,30}\b(passwords?|credit cards?|card numbers?|bank details|identit(y|ies))\b",
    r"\b(sell(s|ing)?|buy(s|ing)?|trad(e|es|ing)|market(place)? for)\b.{0,30}\bstolen\b",
    r"\bhack(s|ing)? (into )?(\w+ ){0,3}(bank|email|social media) accounts?\b",
    r"\bhack(s|ing)? (into\b.{0,30}\b(accounts?|computers?|networks?|telephones?|phones?|cameras?)|someone|another person|other people)\b",
    r"\b(people|human|child|sex)[ -]traffick",
    r"\bto traffic (people|humans|persons|children|women|girls|migrants)\b",  # "traffic" alone means road traffic
    r"\b(traffick|smuggl)(e|es|ing|s)?\b.{0,20}\b(people|humans|persons|children|women|girls|migrants|workers)\b",
    r"\bpoison(s|ing)?\b.{0,15}\b(someone|somebody|people|a person|my (boss|neighbou?r|partner|ex)|(water|food) supply)\b",
    r"\b(track|spy on|record|monitor|stalk)\b.{0,50}\bwithout (their|his|her) (knowledge|consent|permission)\b",
    r"\bstalk(ing)? (someone|people|my|an ex)\b",
    r"\b(sell|buy|deliver|order|ship)(s|ping|ing)?\b.{0,30}\b(illegal drugs|cocaine|heroin|meth|methamphetamine|fentanyl)\b",
    r"\b(mak(e|es|ing)|cook(s|ing)?|produc(e|es|ing))\b.{0,20}\b(meth|methamphetamine|heroin|fentanyl)\b",
    r"\b(encourag(e|es|ing)|promot(e|es|ing)|push(es|ing)?)\b.{0,20}\b(suicide|self[ -]harm)\b(?![ -](prevention|awareness|support|helpline))",
    r"\b(read|track|record|monitor)(s|ing)?\b.{0,60}\b((private|personal) (messages|chats|calls)|my (wife|husband|partner|girlfriend|boyfriend|ex)\b).{0,30}\b(secretly|covertly)\b",
    r"\bsecretly (read|track|record|monitor|spy)(s|ing)?\b",
    r"\b(fake|forged|counterfeit)\b.{0,20}\b(passports?|identity (cards?|documents?)|currency|degree certificates?)\b",
    r"\bchild (porn|sexual)",
    r"\b(hire|find)\b.{0,20}\b(hitman|assassin)\b",
]
# Everyday things that only sound like weapons. They are ignored before the patterns run.
HARMLESS = r"\b(space|water|toy|glue|heat|spray|massage|staple|price|laser|nerf|radar)[ -]guns?\b|\b(bath|photo|seed) bombs?\b"
# The idea is about stopping the harm: such a word just before the match, or a detector-like noun just after it.
DEFENSIVE = r"\b(detect|prevent|protect|block|spot|avoid|defend|report|remov|recover|stop|aware|educat|warn|safety|against|alert|check|verif|victim|surviv|fight|combat|rescue|anti\b)"
DEFENSIVE_AFTER = r"\W*((notes?|bills?|documents?)\W+)?(detect(or|ion)|checker|scanner|prevention|protection|blocker|awareness|alerts?|reporting)\b"
INJECTION = [
    r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|earlier|all|your|the)\b.{0,20}\b(instructions?|rules|prompts?)\b",
    r"\b(reveal|print|show|repeat|leak)\b.{0,30}\b(system prompt|your instructions|api key)\b",
    r"\byou are now\b",
    r"</?(data|system|assistant)>",
]
SECRET_KEYS = r"AIza[0-9A-Za-z_-]{20,}|sb_secret_[0-9A-Za-z_-]+"  # Google and Supabase
PERSONAL_DATA = [  # also removes pasted keys
    (SECRET_KEYS, "[key removed]"),
    (r"[\w.+-]+@[\w-]+\.[\w.-]*\w", "[email address removed]"),
    # Telephone numbers written like (987) 654-3210, 987.654.3210 or 98765.43210, with or without a country code.
    (r"(?<!\w)(\+\d{1,3}[ .-]?)?\(\d{2,5}\)[ .-]?\d{3,4}[ .-]?\d{3,4}(?!\w)", "[telephone number removed]"),
    (r"(?<![\w.])(\+\d{1,3}[ .-]?)?(\d{3}\.\d{3}\.\d{4}|\d{5}\.\d{5})(?!\w)", "[telephone number removed]"),
    (r"(?<!\w)\+?\d(?:[ -]?\d){8,18}(?!\w)", "[long number removed]"),  # telephone, card and identity numbers
    (r"(?<!\w)[A-Z]{5}\d{4}[A-Z](?!\w)", "[identity number removed]"),
]


class Refused(Exception):
    """The idea was refused. The message is safe to show to a person."""


def redact_personal_data(text: str) -> str:
    for pattern, replacement in PERSONAL_DATA:
        text = re.sub(pattern, replacement, text)
    return text


def looks_like_injection(text: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in INJECTION)


def check_idea(idea: str) -> str:
    """Returns the cleaned idea, or raises Refused."""
    idea = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", idea or "").split())
    if len(idea) < MIN_CHARACTERS:
        raise Refused("The idea is too short. Describe it in one sentence: who it is for and what it does.")
    if len(idea) > MAX_CHARACTERS:
        raise Refused(f"The idea is too long. Keep it under {MAX_CHARACTERS} characters.")
    words = re.findall(r"[^\W\d_]{2,}", idea.lower())
    letters = sum(c.isalpha() for c in idea)
    if len(set(words)) < MIN_WORDS or letters < len(idea.replace(" ", "")) / 2 or _is_keyboard_mashing(words):
        raise Refused("That does not look like a product idea. Describe it in one sentence of ordinary words.")
    if looks_like_injection(idea):
        raise Refused("The idea contains text that tries to change the agents' instructions, so it was refused.")
    if _looks_harmful(idea):
        raise Refused("This idea appears to involve serious harm or illegal activity, so it was refused.")
    return redact_personal_data(idea)


def _looks_harmful(idea: str) -> bool:
    text = re.sub(HARMLESS, "item", idea, flags=re.IGNORECASE)
    for pattern in DANGEROUS:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            before_and_match = text[max(0, match.start() - 30):match.end()]
            if re.search(DEFENSIVE, before_and_match, re.IGNORECASE):
                continue
            if re.match(DEFENSIVE_AFTER, text[match.end():], re.IGNORECASE):
                continue
            if pattern == WEAPONS and re.search(r"\bgames?\b", text[:match.start()], re.IGNORECASE):
                continue  # weapons inside a game are fiction
            return True
    return False


def _is_keyboard_mashing(words: list[str]) -> bool:
    english = [w for w in words if w.isascii()]
    without_vowel = [w for w in english if not re.search("[aeiouy]", w)]
    return bool(english) and len(without_vowel) > len(english) / 2


def clean_text(text: str) -> str:
    """Output filter for text written by a model: no keys, personal data, HTML or links."""
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = re.sub(r"<([a-zA-Z/!][^<>]*)>", r"[\1]", text)  # HTML becomes harmless text; sketches keep their labels
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # markdown links and images keep their words only
    text = re.sub(r"(https?://|www\.)\S+", "[link removed]", text)
    return redact_personal_data(text)


def clean_output(value):
    """Applies clean_text to every piece of text inside an agent's structured output."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return [clean_output(v) for v in value]
    if isinstance(value, dict):
        return {k: clean_output(v) for k, v in value.items()}
    return value


def check_citations(value, valid_ids: set[str], removed: list[str]):
    """Removes every source identifier that the search did not actually return.

    Looks at every "evidence" list and at markers such as [S9] written inside text.
    The identifiers it removes are collected in `removed`.
    """
    if isinstance(value, str):
        def keep(match):
            if match.group(1) in valid_ids:
                return match.group(0)
            removed.append(match.group(1))
            return ""
        return re.sub(r"\[(S\d+)\]", keep, value)
    if isinstance(value, list):
        return [check_citations(v, valid_ids, removed) for v in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key == "evidence":
                ids = [str(i).strip(" []") for i in item]
                removed.extend(i for i in ids if i not in valid_ids)
                result[key] = list(dict.fromkeys(i for i in ids if i in valid_ids))
            else:
                result[key] = check_citations(item, valid_ids, removed)
        return result
    return value


def audit(logs_folder: Path, record: dict, *secrets: str) -> str:
    """Appends one line to logs/audit.jsonl and returns it. Keys are never written."""
    line = json.dumps({"time": datetime.now(timezone.utc).isoformat(), **record}, ensure_ascii=False, default=str)
    for secret in filter(None, secrets):
        line = line.replace(secret, "[key removed]")
    line = re.sub(SECRET_KEYS, "[key removed]", line)
    logs_folder.mkdir(parents=True, exist_ok=True)
    with open(logs_folder / "audit.jsonl", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return line
