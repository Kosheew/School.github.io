#!/usr/bin/env python3
"""Збирає статичний сайт гімназії: content/ + templates/ + static/  ->  dist/

    python build.py            збірка для GitHub Pages (адреса з content/settings.json)
    python build.py --serve    локальний перегляд на http://localhost:8000 з автоперезбиранням

Контент — JSON-файли (їх редагує адмінка Pages CMS, див. .pages.yml):
    content/settings.json      назва, контакти, оголошення, цифри на головній
    content/school-year.json   структура року, приймальні дні, вакансії
    content/news/*.json        новини (одна новина = один файл)
    content/documents/*.json   документи (PDF), прив'язані до розділу
    content/pages/*.json       інформаційні сторінки (Про гімназію, Контакти…); поки текст
                               не додано, сторінка показує «Інформацію ще не додано»

Збірка падає з поясненням, якщо контент посилається на файл, якого немає,
тому зламані посилання не потрапляють на живий сайт.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

ROOT = Path(__file__).resolve().parent
CONTENT = ROOT / "content"
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
DIST = ROOT / "dist"

# Порядок важливий: токени -> база -> макет -> компоненти -> сторінки -> рух -> телефони.
CSS_BUNDLE = ["tokens.css", "base.css", "layout.css", "components.css", "pages.css", "schedule.css", "games.css", "motion.css", "mobile.css"]

SECTIONS = {
    "home": "Головне",
    "transparency": "Прозорість",
    "grades-1-4": "1–4 класи",
    "grades-5-9": "5–9 класи",
    "bullying": "Протидія булінгу",
    "useful": "Корисне",
    "integrity": "Академічна доброчесність",
    "criteria": "Критерії оцінювання",
    "gpd": "Група подовженого дня",
    "library": "Шкільна бібліотека",
}

# Кожен "page" має існувати (в PAGES або content/pages/), інакше збірка зупиниться —
# тому пункт меню ніколи не веде на 404.
NAV = [
    {"label": "Головна", "page": "home"},
    {"label": "Новини", "page": "news"},
    {"label": "Про гімназію", "children": [
        {"label": "Про гімназію", "page": "about", "icon": "fa-school"},
        {"label": "Педагогічний колектив", "page": "teachers", "icon": "fa-chalkboard-user"},
        {"label": "Шкільна бібліотека", "page": "library", "icon": "fa-book"},
        {"label": "Прозорість та відкритість", "page": "transparency", "icon": "fa-scale-balanced"},
        {"label": "Контакти", "page": "contacts", "icon": "fa-location-dot"},
    ]},
    {"label": "Освітній процес", "children": [
        {"label": "Розклад уроків", "page": "schedule", "icon": "fa-calendar-days"},
        {"label": "1–4 класи", "page": "grades-1-4", "icon": "fa-shapes"},
        {"label": "5–9 класи", "page": "grades-5-9", "icon": "fa-book-open"},
        {"label": "Критерії оцінювання", "page": "criteria", "icon": "fa-list-check"},
        {"label": "Академічна доброчесність", "page": "integrity", "icon": "fa-award"},
        {"label": "Група подовженого дня (ГПД)", "page": "gpd", "icon": "fa-children"},
        {"label": "Корисна інформація", "page": "useful", "icon": "fa-lightbulb"},
    ]},
    {"label": "Виховання", "children": [
        {"label": "Виховна робота", "page": "upbringing", "icon": "fa-people-group"},
        {"label": "Сторінка психолога", "page": "psychologist", "icon": "fa-hand-holding-heart"},
        {"label": "Інклюзивна освіта", "page": "inclusion", "icon": "fa-universal-access"},
        {"label": "Протидія булінгу", "page": "bullying", "icon": "fa-shield-heart"},
    ]},
    {"label": "Для вас", "children": [
        {"label": "Учням", "page": "for-students", "icon": "fa-user-graduate"},
        {"label": "Батькам", "page": "for-parents", "icon": "fa-people-roof"},
        {"label": "Вчителям", "page": "for-teachers", "icon": "fa-person-chalkboard"},
        {"label": "Ігри на перерву", "page": "games", "icon": "fa-gamepad"},
    ]},
    {"label": "Документи", "page": "documents"},
]

# key -> (шаблон, шлях у dist, заголовок, опис)
PAGES = {
    "home": ("pages/home.html", "", None, None),
    "news": ("pages/news.html", "news/", "Новини", "Усі новини та події Фастівської гімназії № 7."),
    "documents": ("pages/documents.html", "documents/", "Документи", "Усі офіційні документи гімназії з пошуком і фільтрами."),
    "transparency": ("pages/transparency.html", "transparency/", "Прозорість та інформаційна відкритість",
                     "Структура навчального року, приймальні дні, вакансії та офіційні документи."),
    "grades-1-4": ("pages/grades-1-4.html", "grades-1-4/", "1–4 класи", "Початкова школа: типові освітні програми."),
    "grades-5-9": ("pages/grades-5-9.html", "grades-5-9/", "5–9 класи",
                   "Базова середня освіта: нові правила оцінювання (наказ МОН № 1427) та документи."),
    "bullying": ("pages/bullying.html", "bullying/", "Протидія булінгу", "Накази, алгоритми дій та куди звертатися."),
    "useful": ("pages/useful-info.html", "useful-info/", "Корисна інформація", "Критерії оцінювання та матеріали для учнів і батьків."),
    "inclusion": ("pages/inclusion.html", "inclusion/", "Інклюзивна освіта", "Доступність закладу та супровід дітей з ООП."),
    "psychologist": ("pages/psychologist.html", "psychologist/", "Сторінка психолога", "Поради батькам і підтримка дітей."),
    "integrity": ("pages/integrity.html", "academic-integrity/", "Академічна доброчесність",
                  "Положення, накази, склад комісії та правила академічної доброчесності в гімназії."),
    "criteria": ("pages/criteria.html", "criteria/", "Критерії оцінювання",
                 "Критерії оцінювання результатів навчання учнів 5–9 класів з усіх предметів на 2026/2027 навчальний рік."),
    "library": ("pages/library.html", "library/", "Шкільна бібліотека",
                "Бібліотека гімназії: графік, правила, книжкові виставки, електронні підручники, програмова література та результати вибору підручників."),
    "gpd": ("pages/gpd.html", "gpd/", "Група подовженого дня (ГПД)",
            "Групи подовженого дня 2026/2027: режим роботи, вихователі, дії під час повітряної тривоги та накази."),
    "games": ("pages/games.html", "games/", "Ігри на перерву",
              "Міні-ігри для учнів: «Знайди пару» з рівнями складності, зірочками й рекордами."),
    "schedule": ("pages/schedule.html", "schedule/", "Розклад уроків", "Актуальний розклад уроків для всіх класів: на тиждень і на сьогодні."),
}

# Старі адреси сайту -> нові (щоб посилання з Facebook, Viber тощо не зламались).
LEGACY = {
    "indexPfd.html": "transparency/",
    "student 1-4.html": "grades-1-4/",
    "student 5 - 9.html": "grades-5-9/",
    "Bullying.html": "bullying/",
    "useful_information.html": "useful-info/",
    "pageInclusion.html": "inclusion/",
    "pagePsychologist.html": "psychologist/",
    "About.html": "about/",
    "forStudent.html": "for-students/",
    "forTeacher.html": "for-teachers/",
    "forParrents.html": "for-parents/",
}

MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
          "серпня", "вересня", "жовтня", "листопада", "грудня"]


class ContentError(Exception):
    pass


@dataclass
class News:
    slug: str
    title: str
    date: date
    image: str
    body: str
    pinned: bool = False
    tone: str = ""
    link: dict | None = None
    gallery: list = field(default_factory=list)
    excerpt: str = ""
    reading_min: int = 1
    prev: "News | None" = None
    next: "News | None" = None

    @property
    def path(self) -> str:
        return f"news/{self.slug}/"


@dataclass
class Document:
    title: str
    section: str
    file: str
    order: int = 0
    date: date | None = None
    is_new: bool = False
    size_kb: int = 0
    # необов'язкові поля для критеріїв оцінювання
    subject: str = ""
    emoji: str = ""
    grades: str = ""
    area: str = ""
    poster: str = ""
    featured: bool = False


@dataclass
class InfoPage:
    slug: str
    title: str
    lead: str
    icon: str = "fa-circle-info"
    image: str = ""
    body: str = ""
    related: list = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not strip_tags(self.body).strip()


@dataclass
class Site:
    settings: dict
    year: dict
    news: list[News] = field(default_factory=list)
    documents: list[Document] = field(default_factory=list)
    info_pages: list[InfoPage] = field(default_factory=list)
    psych: dict = field(default_factory=dict)
    schedule: dict = field(default_factory=dict)
    quiz: dict = field(default_factory=dict)

    def docs(self, *sections: str) -> list[Document]:
        return [d for d in self.documents if d.section in sections]


# ---------------------------------------------------------------- loading

def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ContentError(f"{path.relative_to(ROOT)}: зламаний JSON ({e})") from e


def need(data: dict, key: str, where: Path):
    if data.get(key) in (None, ""):
        raise ContentError(f"{where.relative_to(ROOT)}: не заповнене поле «{key}»")
    return data[key]


def media(path: str, where: Path) -> str:
    """Перевіряє, що файл з медіатеки існує; повертає шлях без початкового '/'."""
    clean = path.lstrip("/")
    if not (ROOT / clean).is_file():
        raise ContentError(f"{where.relative_to(ROOT)}: файл «{path}» не знайдено")
    return clean


def parse_date(value: str | None, where: Path) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except ValueError as e:
        raise ContentError(f"{where.relative_to(ROOT)}: дата «{value}» має бути у форматі РРРР-ММ-ДД") from e


def strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s)).replace("\xa0", " ")


def prepare_calendar(year: dict, where: Path) -> None:
    """Перевіряє семестри, канікули й точку відліку тижнів A/B; готує дані для сторінок і JS."""
    def d(v, label):
        out = parse_date(v, where)
        if out is None:
            raise ContentError(f"{where.relative_to(ROOT)}: не заповнена дата «{label}»")
        return out

    holidays = []
    for h in year.get("holidays") or []:
        start, end = d(h.get("start"), h.get("title", "канікули")), d(h.get("end"), h.get("title", "канікули"))
        if end < start:
            raise ContentError(f"{where.relative_to(ROOT)}: «{h.get('title')}» закінчуються раніше, ніж починаються")
        holidays.append({"title": h.get("title") or "Канікули", "start": start, "end": end, "emoji": h.get("emoji", "")})
    holidays.sort(key=lambda h: h["start"])

    ab = year.get("ab_weeks") or {}
    if ab.get("anchor_monday"):
        anchor = d(ab["anchor_monday"], "точка відліку тижнів A/B")
        if anchor.weekday() != 0:
            raise ContentError(f"{where.relative_to(ROOT)}: точка відліку тижнів A/B ({anchor:%d.%m.%Y}) має бути понеділком")
        if ab.get("anchor_week") not in ("A", "B"):
            raise ContentError(f"{where.relative_to(ROOT)}: тиждень точки відліку має бути «A» або «B»")

    def fmt(x):
        return f"{x:%d.%m.%Y}"

    calendar = []
    for sm in year.get("semesters") or []:
        start = d(sm.get("start"), sm.get("title", "семестр"))
        end = parse_date(sm.get("end"), where)
        calendar.append({"title": sm.get("title", ""), "start": start, "break": False,
                         "dates": f"{fmt(start)} — {fmt(end)}" if end else f"з {fmt(start)}"})
    for h in holidays:
        calendar.append({"title": h["title"], "start": h["start"], "break": True,
                         "dates": f"{fmt(h['start'])} — {fmt(h['end'])}"})
    calendar.sort(key=lambda x: x["start"])
    year["calendar"] = calendar

    # канікули для показу на сторінці розкладу (+ літні — з дня після кінця навчального року)
    year_end = max((parse_date(sm.get("end"), where) for sm in year.get("semesters") or [] if sm.get("end")), default=None)
    holiday_list = [dict(h, days=(h["end"] - h["start"]).days + 1) for h in holidays]
    if year_end:
        holiday_list.append({"title": "Літні канікули", "start": year_end + timedelta(days=1), "end": None,
                             "emoji": "☀️", "days": None})
    year["holiday_list"] = holiday_list
    # те, що потрібно браузеру, щоб визначити «сьогодні»: канікули й чергування тижнів
    sem_dates = [(parse_date(sm.get("start"), where), parse_date(sm.get("end"), where)) for sm in year.get("semesters") or []]
    year_start = min((st for st, _ in sem_dates if st), default=None)
    year_end = max((en for _, en in sem_dates if en), default=None)
    year["calendar_js"] = {
        "yearStart": year_start.isoformat() if year_start else None,
        "yearEnd": year_end.isoformat() if year_end else None,
        "holidays": [{**h, "start": h["start"].isoformat(), "end": h["end"].isoformat()} for h in holidays],
        "ab": {"anchor": ab.get("anchor_monday"), "week": ab.get("anchor_week"),
               "skipHolidayWeeks": bool(ab.get("skip_holiday_weeks", True))} if ab.get("anchor_monday") else None,
    }


def load() -> Site:
    settings = read_json(CONTENT / "settings.json")
    year = read_json(CONTENT / "school-year.json")
    prepare_calendar(year, CONTENT / "school-year.json")
    site = Site(settings=settings, year=year)
    sched_file = CONTENT / "schedule.json"
    site.schedule = read_json(sched_file) if sched_file.exists() else {}
    site.schedule.setdefault("classes", []); site.schedule.setdefault("bells", [])
    site.schedule.setdefault("days", ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця"])
    site.schedule["updated_date"] = parse_date(site.schedule.get("updated"), sched_file)
    # дзвінки: «ГГ:ХХ», кожен урок закінчується до початку наступного
    bells, prev_end = [], None
    for x in site.schedule["bells"]:
        st, en = str(x.get("start", "")).strip().replace(".", ":"), str(x.get("end", "")).strip().replace(".", ":")
        if not re.fullmatch(r"\d{1,2}:\d{2}", st) or not re.fullmatch(r"\d{1,2}:\d{2}", en):
            raise ContentError(f"content/schedule.json: дзвінок уроку {x.get('n')} має бути у форматі 08:00 (зараз «{st}»–«{en}»)")
        st, en = st.zfill(5), en.zfill(5)
        if en <= st or (prev_end and st < prev_end):
            raise ContentError(f"content/schedule.json: час уроку {x.get('n')} ({st}–{en}) перетинається з попереднім")
        bells.append({"n": int(x["n"]), "start": st, "end": en})
        prev_end = en
    site.schedule["bells"] = bells
    site.year.setdefault("calendar_js", {})["bells"] = bells
    quiz_file = CONTENT / "quiz.json"
    site.quiz = read_json(quiz_file) if quiz_file.exists() else {"questions": []}
    for i, q in enumerate(site.quiz.get("questions") or [], 1):
        opts = q.get("options") or []
        if not q.get("q") or len(opts) < 2 or not isinstance(q.get("answer"), int) or not 0 <= q["answer"] < len(opts):
            raise ContentError(f"content/quiz.json: питання №{i} — потрібні текст, щонайменше 2 варіанти й номер правильної відповіді (з 0)")
    psych_file = CONTENT / "psychologist.json"
    site.psych = read_json(psych_file) if psych_file.exists() else {}
    site.psych.setdefault("resources", []); site.psych.setdefault("principles", [])
    for r in site.psych["resources"]:
        for k in ("title", "drive_url"):
            need(r, k, psych_file)

    for p in sorted((CONTENT / "news").glob("*.json")):
        d = read_json(p)
        text = " ".join(strip_tags(d.get("body", "")).split())
        excerpt = text if len(text) <= 180 else text[:180].rsplit(" ", 1)[0] + "…"
        site.news.append(News(
            slug=re.sub(r"^\d{4}-\d{2}-\d{2}-", "", p.stem),
            title=need(d, "title", p),
            date=parse_date(need(d, "date", p), p),
            image=media(need(d, "image", p), p),
            body=need(d, "body", p),
            pinned=bool(d.get("pinned")),
            tone=d.get("tone", ""),
            link=d.get("link") if (d.get("link") or {}).get("url") else None,
            gallery=[media(g, p) for g in (d.get("gallery") or []) if g],
            excerpt=excerpt,
            reading_min=max(1, round(len(text.split()) / 180)),
        ))
    slugs = [n.slug for n in site.news]
    if len(slugs) != len(set(slugs)):
        raise ContentError("content/news: дві новини мають однакову назву файлу")
    site.news.sort(key=lambda n: (n.date, n.slug), reverse=True)
    for i, n in enumerate(site.news):
        n.next = site.news[i - 1] if i > 0 else None          # новіша
        n.prev = site.news[i + 1] if i + 1 < len(site.news) else None  # старіша

    for p in sorted((CONTENT / "documents").glob("*.json")):
        d = read_json(p)
        section = need(d, "section", p)
        if section not in SECTIONS:
            raise ContentError(f"{p.relative_to(ROOT)}: невідомий розділ «{section}» ({', '.join(SECTIONS)})")
        f = media(need(d, "file", p), p)
        site.documents.append(Document(
            title=need(d, "title", p), section=section, file=f,
            order=int(d.get("order") or 0), date=parse_date(d.get("date"), p),
            is_new=bool(d.get("is_new")), size_kb=max(1, (ROOT / f).stat().st_size // 1024),
            subject=d.get("subject", ""), emoji=d.get("emoji", ""), grades=d.get("grades", ""),
            area=d.get("area", ""), featured=bool(d.get("featured")),
            poster=media(d["poster"], p) if d.get("poster") else "",
        ))
    site.documents.sort(key=lambda x: (not x.is_new, x.order, x.title))

    # Кожен PDF з медіатеки має бути у списку документів — інакше його не видно на сайті.
    listed = {d.file for d in site.documents} | {d.poster for d in site.documents if d.poster}
    orphans = sorted(p.relative_to(ROOT).as_posix() for p in (STATIC / "media" / "docs").rglob("*.pdf")
                     if p.relative_to(ROOT).as_posix() not in listed)
    if orphans:
        raise ContentError("ці PDF є в static/media/docs, але не додані в content/documents "
                           "(їх не видно на сайті): " + ", ".join(orphans))

    for p in sorted((CONTENT / "pages").glob("*.json")):
        d = read_json(p)
        site.info_pages.append(InfoPage(
            slug=p.stem, title=need(d, "title", p), lead=need(d, "lead", p),
            icon=d.get("icon") or "fa-circle-info",
            image=media(d["image"], p) if d.get("image") else "",
            body=d.get("body", ""), related=list(d.get("related") or []),
        ))
    return site


# ---------------------------------------------------------------- rendering

def file_hash(paths: list[Path]) -> str:
    h = hashlib.sha1()
    for p in paths:
        h.update(p.read_bytes())
    return h.hexdigest()[:10]


def publish(out: Path) -> None:
    """Підміняє dist/ щойно зібраною папкою (перейменування — майже миттєве)."""
    old = ROOT / f".dist-old-{os.getpid()}-{time.time_ns()}"
    for attempt in range(20):  # Windows може тримати файл, який саме віддає сервер
        try:
            if DIST.exists():
                DIST.rename(old)
            out.rename(DIST)
            break
        except OSError:
            if old.exists() and not DIST.exists():
                old.rename(DIST)
            time.sleep(0.1)
    else:
        shutil.rmtree(out, ignore_errors=True)
        raise ContentError("не вдалося оновити dist/ — файли зайняті іншим процесом")
    shutil.rmtree(old, ignore_errors=True)


def build(base: str, *, dev: bool = False) -> None:
    started = time.perf_counter()
    site = load()
    s = site.settings

    # Збираємо в тимчасову папку й підміняємо dist/ одним кроком: сервер і браузер ніколи не
    # бачать напівзібраний сайт, а два одночасні запуски не псують один одному файли.
    for stale in [*ROOT.glob(".dist-build-*"), *ROOT.glob(".dist-old-*")]:
        if time.time() - stale.stat().st_mtime > 60:  # залишки від збірок, що впали
            shutil.rmtree(stale, ignore_errors=True)
    OUT = ROOT / f".dist-build-{os.getpid()}-{time.time_ns()}"
    shutil.copytree(STATIC, OUT / "static", ignore=shutil.ignore_patterns("css"))

    css_files = [STATIC / "css" / n for n in CSS_BUNDLE]
    (OUT / "static/css").mkdir(parents=True, exist_ok=True)
    (OUT / "static/css/site.css").write_text(
        "\n".join(f"/* {p.name} */\n" + p.read_text(encoding="utf-8") for p in css_files), encoding="utf-8")
    version = file_hash(css_files + sorted((STATIC / "js").glob("*.js")))

    site_url = s["site_url"].rstrip("/") + "/"

    # Відносні посилання ("../static/...") працюють на будь-якій адресі: github.io/<repo>/,
    # власному домені й навіть відкриті з диска. Лише 404.html GitHub віддає з будь-якої
    # глибини, тому йому — абсолютний base.
    current = {"root": ""}

    def url(path: str = "") -> str:
        if re.match(r"^(https?:|mailto:|tel:|viber:|#)", path):
            return path
        return current["root"] + path.lstrip("/")

    pages = dict(PAGES)
    for ip in site.info_pages:
        if ip.slug in pages:
            raise ContentError(f"content/pages/{ip.slug}.json: адреса «{ip.slug}» вже зайнята")
        pages[ip.slug] = ("pages/info.html", f"{ip.slug}/", ip.title, ip.lead)
    missing = [i["page"] for top in NAV for i in [top, *top.get("children", [])]
               if "page" in i and i["page"] not in pages]
    for ip in site.info_pages:
        missing += [r for r in ip.related if r not in pages]
    if missing:
        raise ContentError("меню або «related» посилаються на сторінки, яких немає: " + ", ".join(missing)
                           + " — створіть content/pages/<назва>.json")
    info_by_slug = {ip.slug: ip for ip in site.info_pages}

    def page_url(key: str) -> str:
        return url(pages[key][1])

    def page_title(key: str) -> str:
        return pages[key][2] or s["short_name"]

    def absolute(path: str = "") -> str:
        return site_url + path.lstrip("/")

    def fix_links(markup: str) -> str:
        """Відносні посилання з редактора (static/..., grades-5-9/) -> з урахуванням base."""
        return re.sub(r'(src|href)="(?!https?:|mailto:|tel:|#|/)([^"]+)"',
                      lambda m: f'{m.group(1)}="{url(m.group(2))}"', markup)

    def human_date(d: date | None) -> str:
        return f"{d.day} {MONTHS[d.month - 1]} {d.year}" if d else ""

    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "xml"]),
                      undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    def subject_hue(name: str) -> int:
        """Сталий колір для предмета: однаковий предмет — однаковий відтінок у всіх класах."""
        import zlib
        return zlib.crc32(name.lower().encode("utf-8")) % 360

    def plural(n: int, one: str, few: str, many: str) -> str:
        n = abs(int(n))
        if n % 10 == 1 and n % 100 != 11:
            return one
        return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many

    env.filters.update(human_date=human_date, fix_links=fix_links, hue=subject_hue, plural=plural)
    env.globals.update(
        site=site, s=s, nav=NAV, sections=SECTIONS, url=url, page_url=page_url, page_title=page_title, absolute=absolute,
        asset=lambda p: f"{url(p)}?v={version}", dev=dev, today=date.today(),
        build_time=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
    )

    def render(template: str, out: str, **ctx) -> None:
        target = OUT / out / "index.html" if out.endswith("/") or out == "" else OUT / out
        depth = len(target.relative_to(OUT).parts) - 1
        current["root"] = base if out == "404.html" else "../" * depth
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(env.get_template(template).render(**ctx), encoding="utf-8")

    sitemap: list[tuple[str, date | None]] = []
    for key, (tpl, out, title, desc) in pages.items():
        render(tpl, out, page=key, title=title, description=desc or s["description"], path=out,
               info=info_by_slug.get(key))
        sitemap.append((out, None))

    for n in site.news:
        render("pages/news-article.html", n.path, page="news", title=n.title, description=n.excerpt,
               path=n.path, item=n, og_image=n.image)
        sitemap.append((n.path, n.date))

    for old, new in LEGACY.items():
        render("layouts/redirect.html", old, page="", title="Сторінку перенесено", description="",
               path=new, target_path=new)

    render("pages/not-found.html", "404.html", page="", title="Сторінку не знайдено", description="", path="404.html")

    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {absolute('sitemap.xml')}\n", encoding="utf-8")
    entries = "".join(
        f"<url><loc>{html.escape(absolute(p))}</loc>{f'<lastmod>{d.isoformat()}</lastmod>' if d else ''}</url>"
        for p, d in sitemap)
    (OUT / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>',
        encoding="utf-8")

    publish(OUT)
    ms = (time.perf_counter() - started) * 1000
    print(f"✓ {len(pages)} сторінок, {len(site.news)} новин, {len(site.documents)} документів → dist/ ({ms:.0f} мс, base={base})")


# ---------------------------------------------------------------- dev server

def watch_and_rebuild(base: str) -> None:
    def snapshot():
        return {p: p.stat().st_mtime for d in (CONTENT, TEMPLATES, STATIC) for p in d.rglob("*") if p.is_file()}
    last = snapshot()
    me = Path(__file__).resolve()
    my_mtime = me.stat().st_mtime
    while True:
        time.sleep(0.7)
        if me.stat().st_mtime != my_mtime:
            # змінився сам збирач — перезапускаємо процес, щоб підхопити новий код
            print("↻ build.py змінено — перезапуск сервера…", flush=True)
            os.execv(sys.executable, [sys.executable, *sys.argv])
        now = snapshot()
        if now != last:
            last = now
            try:
                build(base, dev=True)
            except ContentError as e:
                print(f"✗ {e}")
            except Exception as e:  # шаблонні помилки показуємо, але сервер не падає
                print(f"✗ {type(e).__name__}: {e}")


def serve(port: int, open_browser: bool = True) -> None:
    build("/", dev=True)
    threading.Thread(target=watch_and_rebuild, args=("/",), daemon=True).start()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(DIST), **kw)

        def log_message(self, *a):
            pass

        def send_error(self, code, message=None, explain=None):
            if code == 404 and (DIST / "404.html").exists():
                body = (DIST / "404.html").read_bytes()
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                super().send_error(code, message, explain)

    print(f"→ http://127.0.0.1:{port}  (Ctrl+C — зупинити; зміни в content/templates/static перезбираються самі)")
    if open_browser:
        import webbrowser
        threading.Timer(0.6, webbrowser.open, args=(f"http://127.0.0.1:{port}/",)).start()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true", help="локальний сервер з автоперезбиранням")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-open", action="store_true", help="не відкривати браузер автоматично")
    ap.add_argument("--base", help="базовий шлях (за замовчуванням — шлях із site_url)")
    args = ap.parse_args()
    try:
        if args.serve:
            serve(args.port, open_browser=not args.no_open)
        else:
            base = args.base or urlparse(read_json(CONTENT / "settings.json")["site_url"]).path or "/"
            build(base if base.endswith("/") else base + "/")
    except ContentError as e:
        print(f"✗ Помилка контенту: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
