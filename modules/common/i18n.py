"""Labels for the PDFs and CSVs the modules produce, in kk / ru / en."""
from __future__ import annotations

LANGS = ("kk", "ru", "en")

_T: dict[str, dict[str, str]] = {
    # common
    "vehicle": {"kk": "Көлік", "ru": "Транспортное средство", "en": "Vehicle"},
    "camera": {"kk": "Камера", "ru": "Камера", "en": "Camera"},
    "status": {"kk": "Күйі", "ru": "Статус", "en": "Status"},
    "duration": {"kk": "Ұзақтығы", "ru": "Длительность", "en": "Duration"},
    "tz_note": {"kk": "Уақыт: Asia/Almaty", "ru": "Время: Asia/Almaty", "en": "Times: Asia/Almaty"},
    "no_photo": {"kk": "Фото жоқ", "ru": "Фото недоступно", "en": "Photo unavailable"},
    "generated": {"kk": "Құрылған уақыты", "ru": "Сформировано", "en": "Generated"},
    "yes": {"kk": "иә", "ru": "да", "en": "yes"},
    "no": {"kk": "жоқ", "ru": "нет", "en": "no"},
    "category": {"kk": "Санат", "ru": "Категория", "en": "Category"},
    "plate": {"kk": "Нөмір", "ru": "Госномер", "en": "Plate"},
    # yellow line
    "yl.title": {"kk": "Бұзушылық дәлелі", "ru": "Доказательство нарушения", "en": "Violation evidence"},
    "yl.zone": {"kk": "Аймақ", "ru": "Зона", "en": "Zone"},
    "yl.meaning": {"kk": "Құқықтық мағынасы", "ru": "Правовое значение", "en": "Legal meaning"},
    "yl.started": {"kk": "Тоқтау басталды", "ru": "Начало остановки", "en": "Stop started"},
    "yl.flagged": {"kk": "Бұзушылық тіркелді", "ru": "Нарушение зафиксировано", "en": "Flagged"},
    "yl.ended": {"kk": "Аяқталды", "ru": "Окончание", "en": "Ended"},
    "yl.limit": {"kk": "Рұқсат етілген уақыт", "ru": "Допустимое время", "en": "Allowed time"},
    "yl.fine_ref": {"kk": "Айыппұл (анықтама)", "ru": "Штраф (справочно)", "en": "Fine (reference)"},
    "yl.reject_reason": {"kk": "Қабылдамау себебі", "ru": "Причина отклонения", "en": "Reject reason"},
    "yl.description": {"kk": "Сипаттама", "ru": "Описание", "en": "Description"},
    "yl.photo_start": {"kk": "Тоқтаудың басы", "ru": "Начало остановки", "en": "Stop started"},
    "yl.photo_flag": {"kk": "Шектен асқан сәт", "ru": "Превышение лимита", "en": "Limit exceeded"},
    "yl.candidate_note": {
        "kk": "үміткер, оператордың растауын қажет етеді",
        "ru": "кандидат, требует подтверждения оператора",
        "en": "candidate, requires operator confirmation",
    },
    "yl.disclaimer": {
        "kk": "Жүйе айыппұл салмайды: ол оператор тексеретін ықтимал бұзушылықтарды белгілейді. "
              "Айыппұл сомасы тек анықтама үшін (ӘҚБтК 597-бап).",
        "ru": "Система не выносит штрафы: она отмечает возможные нарушения для проверки оператором. "
              "Сумма штрафа указана справочно (КоАП РК, ст. 597).",
        "en": "The system does not issue fines: it flags possible violations for an operator to review. "
              "The fine is shown for reference only (Code of Administrative Offences, art. 597).",
    },
    "yl.mrp": {"kk": "АЕК", "ru": "МРП", "en": "MRP"},
    "yl.repeat": {"kk": "бір жыл ішінде қайталанған", "ru": "повторно в течение года", "en": "repeat within a year"},
    "yl.law": {
        "kk": "ҚР Жол жүрісі қағидалары (ІІМ 30.06.2023 №534 бұйрығы), 2-қосымша",
        "ru": "Правила дорожного движения РК (приказ МВД от 30.06.2023 №534), приложение 2",
        "en": "Traffic Rules of Kazakhstan (MIA Order No. 534 of 30.06.2023), Appendix 2",
    },
    "csv.id": {"kk": "id", "ru": "id", "en": "id"},
    # parking
    "pk.title": {"kk": "Тұрақ түбіртегі", "ru": "Квитанция за парковку", "en": "Parking receipt"},
    "pk.space": {"kk": "Орын", "ru": "Место", "en": "Space"},
    "pk.entry": {"kk": "Кіру", "ru": "Въезд", "en": "Entry"},
    "pk.exit": {"kk": "Шығу", "ru": "Выезд", "en": "Exit"},
    "pk.amount": {"kk": "Сомасы", "ru": "Сумма", "en": "Amount"},
    "pk.tariff": {"kk": "Тариф", "ru": "Тариф", "en": "Tariff"},
    "pk.grace": {"kk": "Тегін уақыт", "ru": "Бесплатный период", "en": "Free period"},
    "pk.day_rate": {"kk": "Күндізгі", "ru": "Дневной", "en": "Day"},
    "pk.night_rate": {"kk": "Түнгі", "ru": "Ночной", "en": "Night"},
    "pk.cap": {"kk": "Тәуліктік шек", "ru": "Суточный лимит", "en": "Daily cap"},
    "pk.per_hour": {"kk": "₸/сағ", "ru": "₸/час", "en": "₸/h"},
    "pk.unit.hour": {"kk": "минуттық есеп", "ru": "поминутно", "en": "per minute"},
    "pk.unit.started_hour": {"kk": "басталған сағат", "ru": "за начатый час", "en": "per started hour"},
    "pk.multiplier": {"kk": "Коэффициент", "ru": "Коэффициент", "en": "Multiplier"},
    "pk.photo_entry": {"kk": "Кіру суреті", "ru": "Фото въезда", "en": "Entry photo"},
    "pk.photo_exit": {"kk": "Шығу суреті", "ru": "Фото выезда", "en": "Exit photo"},
    "pk.open_note": {
        "kk": "Сессия әлі ашық: сома ағымдағы уақытқа есептелген.",
        "ru": "Сессия ещё открыта: сумма рассчитана на текущий момент.",
        "en": "Session still open: the amount is as of now.",
    },
    "pk.fine_info": {
        "kk": "Ақы төленбеген тұрақ үшін айыппұл (ӘҚБтК 597-бап 4-1 бөлігі): 1 АЕК = {fine}. Тек ақпарат үшін.",
        "ru": "Штраф за неоплаченную парковку (КоАП РК ст. 597 ч. 4-1): 1 МРП = {fine}. Только для информации.",
        "en": "Unpaid parking fine (Code of Administrative Offences art. 597 part 4-1): 1 MRP = {fine}. Info only.",
    },
    # enums
    "enum.cls.car": {"kk": "жеңіл көлік", "ru": "легковой", "en": "car"},
    "enum.cls.truck": {"kk": "жүк көлігі", "ru": "грузовой", "en": "truck"},
    "enum.cls.bus": {"kk": "автобус", "ru": "автобус", "en": "bus"},
    "enum.cls.motorcycle": {"kk": "мотоцикл", "ru": "мотоцикл", "en": "motorcycle"},
    "enum.body.sedan": {"kk": "седан", "ru": "седан", "en": "sedan"},
    "enum.body.hatchback": {"kk": "хэтчбек", "ru": "хэтчбек", "en": "hatchback"},
    "enum.body.suv": {"kk": "жол талғамайтын", "ru": "внедорожник", "en": "SUV"},
    "enum.body.crossover": {"kk": "кроссовер", "ru": "кроссовер", "en": "crossover"},
    "enum.body.minivan": {"kk": "минивэн", "ru": "минивэн", "en": "minivan"},
    "enum.body.pickup": {"kk": "пикап", "ru": "пикап", "en": "pickup"},
    "enum.body.van": {"kk": "фургон", "ru": "фургон", "en": "van"},
    "enum.body.unknown": {"kk": "белгісіз", "ru": "неизвестно", "en": "unknown"},
    "enum.colour.white": {"kk": "ақ", "ru": "белый", "en": "white"},
    "enum.colour.black": {"kk": "қара", "ru": "чёрный", "en": "black"},
    "enum.colour.grey": {"kk": "сұр", "ru": "серый", "en": "grey"},
    "enum.colour.silver": {"kk": "күміс түсті", "ru": "серебристый", "en": "silver"},
    "enum.colour.red": {"kk": "қызыл", "ru": "красный", "en": "red"},
    "enum.colour.blue": {"kk": "көк", "ru": "синий", "en": "blue"},
    "enum.colour.green": {"kk": "жасыл", "ru": "зелёный", "en": "green"},
    "enum.colour.yellow": {"kk": "сары", "ru": "жёлтый", "en": "yellow"},
    "enum.colour.brown": {"kk": "қоңыр", "ru": "коричневый", "en": "brown"},
    "enum.colour.beige": {"kk": "беж", "ru": "бежевый", "en": "beige"},
    "enum.colour.orange": {"kk": "қызғылт сары", "ru": "оранжевый", "en": "orange"},
    "enum.colour.unknown": {"kk": "белгісіз", "ru": "неизвестно", "en": "unknown"},
    "enum.zone.yellow_1_4": {"kk": "1.4 тұтас сары сызық", "ru": "1.4 сплошная жёлтая линия", "en": "1.4 solid yellow line"},
    "enum.zone.yellow_1_10": {"kk": "1.10 үзік сары сызық", "ru": "1.10 прерывистая жёлтая линия", "en": "1.10 dashed yellow line"},
    "enum.zone.yellow_1_17": {"kk": "1.17 сары ирек сызық", "ru": "1.17 жёлтая зигзагообразная линия", "en": "1.17 yellow zigzag"},
    "legal.yellow_1_4": {
        "kk": "Тоқтауға тыйым салынған (3.27 белгісімен бірге). Тоқтау рұқсат етілген уақыттан ұзақ болғанда белгіленеді.",
        "ru": "Остановка запрещена (вместе со знаком 3.27). Отмечается, если машина стоит дольше допустимого времени.",
        "en": "Stopping prohibited (with sign 3.27). Flagged when a car stands longer than the allowed time.",
    },
    "legal.yellow_1_10": {
        "kk": "Тұраққа қоюға тыйым салынған (3.28–3.30 белгілерімен). 5 минутқа дейін тоқтауға болады; "
              "5 минуттан ұзақ тұру тұраққа қою болып саналады.",
        "ru": "Стоянка запрещена (со знаками 3.28–3.30). Остановка до 5 минут разрешена; "
              "более 5 минут считается стоянкой.",
        "en": "Parking prohibited (with signs 3.28–3.30). Stopping up to 5 minutes is allowed; "
              "more than 5 minutes counts as parking.",
    },
    "legal.yellow_1_17": {
        "kk": "Бағыттық көлік аялдамасы немесе такси тұрағы. ЖҚЕ 87(7)-т.: алаңда және одан 15 м жақын "
              "тоқтауға тыйым салынған, M2/M3 автобустарынан басқа. Такси мен бағыттық көлік босатылған.",
        "ru": "Остановка маршрутного транспорта или стоянка такси. П. 87(7) ПДД: остановка на площадке и ближе "
              "15 м от неё запрещена, кроме автобусов M2/M3. Такси и маршрутный транспорт освобождены.",
        "en": "Route-transport stop or taxi stand. Rules §87(7): stopping on the area and within 15 m of it is "
              "prohibited, except M2/M3 buses. Taxis and route transport are exempt.",
    },
    "enum.vstatus.pending": {"kk": "қаралуда", "ru": "на проверке", "en": "pending"},
    "enum.vstatus.confirmed": {"kk": "расталды", "ru": "подтверждено", "en": "confirmed"},
    "enum.vstatus.rejected": {"kk": "қабылданбады", "ru": "отклонено", "en": "rejected"},
    "enum.sstate.grace": {"kk": "тегін кезең", "ru": "бесплатный период", "en": "grace"},
    "enum.sstate.billable": {"kk": "ақылы", "ru": "платно", "en": "billable"},
    "enum.sstate.closed": {"kk": "жабық", "ru": "закрыта", "en": "closed"},
    "enum.category.taxi": {"kk": "такси", "ru": "такси", "en": "taxi"},
    "enum.category.route": {"kk": "маршрут көлігі", "ru": "маршрутный транспорт", "en": "route transport"},
    "enum.category.municipal": {"kk": "коммуналдық қызмет", "ru": "коммунальная служба", "en": "municipal"},
    "enum.category.emergency": {"kk": "жедел қызмет", "ru": "экстренная служба", "en": "emergency"},
    "enum.category.subscriber": {"kk": "абонемент", "ru": "абонент", "en": "subscriber"},
    "enum.category.resident": {"kk": "тұрғын", "ru": "житель", "en": "resident"},
    "enum.category.disabled": {"kk": "мүгедектігі бар адам", "ru": "инвалид", "en": "disabled"},
    "enum.category.staff": {"kk": "қызметкер", "ru": "сотрудник", "en": "staff"},
}


def lang_of(lang: str | None) -> str:
    return lang if lang in LANGS else "ru"


def tr(lang: str, key: str, **fmt) -> str:
    entry = _T.get(key)
    if entry is None:
        return key.rsplit(".", 1)[-1]
    s = entry.get(lang) or entry["en"]
    return s.format(**fmt) if fmt else s


def describe_vehicle(lang: str, cls: str | None, body: str | None, colour: str | None) -> str:
    parts = []
    if colour and colour != "unknown":
        parts.append(tr(lang, f"enum.colour.{colour}"))
    if body and body != "unknown":
        parts.append(tr(lang, f"enum.body.{body}"))
    parts.append(tr(lang, f"enum.cls.{cls or 'car'}"))
    return ", ".join(parts)
