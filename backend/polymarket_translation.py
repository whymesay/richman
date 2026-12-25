"""Local OPUS-MT fallback. Only the model packages are downloaded, never user text."""

import calendar
from functools import lru_cache
from hashlib import sha256
import logging
from os import getenv
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
from zipfile import ZipFile

import httpx


PACKAGES = {
    "en_zh": "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab",
    "zh_en": "62e7af5a3a48b530e47b7b3e5c78c2de79073ecd815750d2bf3ab35b4a67da2d",
}
_LOCKS = {key: Lock() for key in PACKAGES}
HAN = re.compile(r"[\u3400-\u9fff]")
# Names, abbreviations and common market phrases often mistranslated by a general model.
TERMS = {
    "比特币": "Bitcoin", "以太坊": "Ethereum", "以太币": "Ethereum", "狗狗币": "Dogecoin",
    "加密货币": "Crypto", "美联储": "Fed", "美联储降息": "Fed rate cuts", "美联储加息": "Fed rate hike",
    "降息": "rate cuts", "加息": "rate hike", "美国大选": "US presidential election", "美国总统": "US President",
    "特朗普": "Trump", "川普": "Trump", "马斯克": "Elon Musk", "英伟达": "Nvidia", "特斯拉": "Tesla",
    "标普500": "S&P 500", "纳斯达克": "Nasdaq", "金价": "gold", "黄金": "gold", "原油": "oil",
    "美国经济衰退": "US recession", "经济衰退": "recession", "股价": "price", "价格": "price",
    "俄乌": "Russia Ukraine", "停火": "ceasefire", "乌克兰": "Ukraine", "俄罗斯": "Russia",
    "伊朗": "Iran", "以色列": "Israel", "美国": "US", "中国": "China", "日本": "Japan",
    "苹果公司": "Apple", "谷歌": "Google", "微软": "Microsoft", "人工智能": "AI", "利率": "interest rate",
    "世界杯": "World Cup", "通胀": "inflation", "非农": "nonfarm payrolls", "消费者价格指数": "CPI",
    **{f"{n}月": calendar.month_name[n] for n in range(1, 13)},
}
_TERM = re.compile("(" + "|".join(map(re.escape, sorted(TERMS, key=len, reverse=True))) + r"|[0-9]{4}年)")


class TranslationUnavailable(Exception):
    pass


def _package(direction: str) -> Path:
    root = Path(getenv("RICHMAN_TRANSLATION_CACHE") or Path.home() / ".cache/richman/translations")
    name = f"translate-{direction}-1_9"
    directory = root / name
    if directory.is_dir():
        return directory
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as temp:
        archive = Path(temp) / "package.zip"
        digest = sha256()
        with httpx.stream("GET", f"https://argos-net.com/v1/{name}.argosmodel", timeout=30) as response, archive.open("wb") as output:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                if output.tell() + len(chunk) > 80_000_000:
                    raise TranslationUnavailable
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != PACKAGES[direction]:
            raise TranslationUnavailable
        with ZipFile(archive) as package:
            for file in ("sentencepiece.model", "model/model.bin", "model/config.json", "model/shared_vocabulary.json", "README.md"):
                package.extract(f"{name}/{file}", temp)
        try:
            (Path(temp) / name).rename(directory)
        except OSError:
            if not directory.is_dir():  # Another worker may already have installed it.
                raise
    return directory


@lru_cache(maxsize=2)
def _model(direction: str):
    import ctranslate2
    from sentencepiece import SentencePieceProcessor

    directory = _package(direction)
    return (SentencePieceProcessor(model_file=str(directory / "sentencepiece.model")),
            ctranslate2.Translator(str(directory / "model"), device="cpu", intra_threads=2, compute_type="int8"))


def translate(texts: list[str], direction: str = "en_zh") -> list[str]:
    if not texts:
        return []
    try:
        with _LOCKS[direction]:
            processor, translator = _model(direction)
            tokens = processor.encode(texts, out_type=str)
            if any(len(row) > 512 for row in tokens):
                raise TranslationUnavailable
            results = translator.translate_batch(tokens, beam_size=3, max_batch_size=16, max_input_length=512,
                                                 max_decoding_length=512)
            output = ["".join(row.hypotheses[0]).replace("▁", " ").strip() for row in results]
            if any(not text or len(row.hypotheses[0]) >= 512 for text, row in zip(output, results, strict=True)):
                raise TranslationUnavailable
            return output
    except TranslationUnavailable:
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning("Local translation unavailable (%s)", type(exc).__name__)
        raise TranslationUnavailable from exc


@lru_cache(maxsize=256)
def search_english(query: str) -> str:
    # Keep known entities and dates out of the neural model. A short phrase
    # containing Latin symbols can otherwise lose the subject or its ticker.
    parts = [part.strip() for part in _TERM.split(query) if part.strip()]
    missing = list(dict.fromkeys(part for part in parts if part not in TERMS and HAN.search(part)
                                 and not re.fullmatch(r"[0-9]{4}年", part)))
    words = dict(TERMS)
    if missing:
        try:
            words.update(zip(missing, translate(missing, "zh_en"), strict=True))
        except TranslationUnavailable:
            # Keep known names searchable if the local model is offline.
            if not any(part in TERMS for part in parts):
                raise
    return " ".join(words.get(part, part.removesuffix("年")).strip(" .?!") for part in parts).strip() or query


_RESOLVE = re.compile(r'^(?:This market|It) (?:will )?(immediately )?resolves? to ["“]([^"”]{1,80})["”] if (.+)$', re.IGNORECASE)
_OTHERWISE = re.compile(r'^Otherwise,? (?:this market|it) (?:will )?resolves? to ["“]([^"”]{1,80})["”]\.?$', re.IGNORECASE)
_SOURCE = re.compile(r'^The (primary )?resolution source for this market (?:is|will be) (.+)$', re.IGNORECASE)

# Translate only exact known time ranges. Any rule variation goes through the full translation path.
_CANDLE = re.compile(
    r'any Binance 1[ -]minute candle for (?:[\w -]+ \()?([A-Z0-9]+/[A-Z0-9]+)\)? (.+?)'
    r' has a final ["“]?(High|Low)["”]? price equal to or (greater|less) than the price specified in the title\.?'
)
_RANGES = {
    "between the creation of this market through 11:59 PM ET on the last day of the year specified in the title":
        "从市场创建时起至标题所示年份最后一天的美东时间 23:59",
    "during the month specified in the title (from 00:00 AM ET on the first day to 11:59 PM ET on the last),":
        "在标题所示月份内（美东时间当月首日 00:00 至最后一日 23:59）",
    "on the date specified in the title, between 12:00 AM ET and 11:59 PM ET":
        "在标题所示日期的美东时间 00:00 至 23:59 之间",
}


def _candle_condition(sentence: str) -> str | None:
    match = _CANDLE.fullmatch(sentence)
    if not match or match[2] not in _RANGES:
        return None
    field = "最高价" if match[3] == "High" else "最低价"
    comparison = "大于或等于" if match[4] == "greater" else "小于或等于"
    return f"{_RANGES[match[2]]}，Binance {match[1]} 任意一根 1 分钟 K 线的最终{field}{comparison}标题所示价格"


def _terminology(sentence: str) -> str:
    for term, replacement in (
        ("分辨率来源", "结算依据"), ("决议来源", "结算依据"), ("解决这个市场", "本市场结算"),
        ("联邦开放市场委员会", "联邦公开市场委员会"), ("联邦目标资金范围", "联邦基金利率目标区间"),
        ("目标联邦基金范围", "联邦基金利率目标区间"), ("联邦资金利率", "联邦基金利率"),
        ("1分钟蜡烛", "1 分钟 K 线"), ("一分钟的蜡烛", "1 分钟 K 线"),
    ):
        sentence = sentence.replace(term, replacement)
    return sentence[:-1] + "。" if sentence.endswith(".") else sentence


@lru_cache(maxsize=64)
def rules_chinese(text: str) -> str:
    if not text.strip() or len(text) > 24000:
        raise TranslationUnavailable
    # Preserve links, paragraph boundaries and the exact binary payout labels.
    pieces = re.split(r'(https?://[^\s<>]+|\n+|(?<=[.!?])\s+(?=[A-Z]))', text)
    phrases = []
    edits = []
    for index in range(0, len(pieces), 2):
        sentence = pieces[index].strip()
        if not sentence or not re.search("[a-zA-Z]", sentence):
            continue
        if match := _OTHERWISE.fullmatch(sentence):
            pieces[index] = f"否则，市场结算为 {match[1].rstrip('.')}。"
            continue
        if match := _RESOLVE.fullmatch(sentence):
            timing = "立即" if match[1] else ""
            ending = f"，市场{timing}结算为 {match[2]}。"
            if condition := _candle_condition(match[3]):
                pieces[index] = "如果" + condition + ending
                continue
            phrases.append(match[3])
            edits.append((index, "如果", ending))
        elif match := _SOURCE.fullmatch(sentence):
            prefix = "本市场的主要结算依据为" if match[1] else "本市场的结算依据为"
            if re.fullmatch(r"[A-Z][A-Za-z0-9. /&-]{1,60}", match[2]) and len(match[2].split()) <= 4:
                pieces[index] = prefix + match[2].rstrip(".") + "。"
                continue
            phrases.append(match[2])
            edits.append((index, prefix, ""))
        else:
            phrases.append(sentence)
            edits.append((index, "", ""))
    for (index, prefix, suffix), translated in zip(edits, translate(phrases), strict=True):
        phrase = _terminology(translated)
        pieces[index] = prefix + (phrase.rstrip("。") if suffix else phrase) + suffix
    result = "".join(pieces)
    if not HAN.search(result):
        raise TranslationUnavailable
    return result
