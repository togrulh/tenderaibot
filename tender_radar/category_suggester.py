from __future__ import annotations

from dataclasses import dataclass

from tender_radar.scoring import normalize_text


@dataclass(frozen=True)
class CategorySuggestion:
    code: str
    title: str
    matched_terms: tuple[str, ...]


CATEGORY_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("4321", "Kompüter/server avadanlığı", ("server", "kompüter", "komputer", "data center", "avadanlıq")),
    ("4323", "Proqram təminatı", ("proqram", "software", "informasiya sistemi", "veb", "web", "portal")),
    ("8111", "IT xidmətləri və texniki dəstək", ("texniki dəstək", "it xidmət", "sistem inteqrasiya", "helpdesk")),
    ("3400", "Nəqliyyat avadanlığı və nəqliyyat məhsulları", ("yol texnikası", "nəqliyyat", "avtomobil", "yük maşını", "texnika")),
    ("3430", "Nəqliyyat vasitələri üçün hissələr", ("ehtiyat hissə", "ehtiyat hissələri", "avtomobil hissələri", "detal")),
    ("4330", "Tikinti texnikası və avadanlığı", ("tikinti texnikası", "inşaat texnikası", "ekskavator", "buldozer", "kran")),
    ("4500", "Tikinti və inşaat işləri", ("tikinti", "inşaat", "təmir", "quraşdırma", "abadlıq")),
    ("7100", "Memarlıq, mühəndislik və layihələndirmə", ("layihə", "layihələndirmə", "mühəndis", "memarlıq")),
    ("9000", "Ətraf mühit və kommunal xidmətlər", ("ekoloji", "ətraf mühit", "tullantı", "yaşıllaşdırma")),
    ("0910", "Yanacaq və neft məhsulları", ("yanacaq", "benzin", "dizel", "neft")),
    ("3019", "Ofis avadanlığı və ləvazimatları", ("ofis", "dəftərxana", "printer", "kartric")),
    ("3900", "Mebel və interyer", ("mebel", "stol", "stul", "dolab")),
    ("1800", "Geyim və fərdi ləvazimat", ("geyim", "uniforma", "ayaqqabı", "kostyum")),
    ("1500", "Ərzaq və qida məhsulları", ("ərzaq", "qida", "yemək", "meyvə", "tərəvəz")),
)


def suggest_categories(text: str, *, limit: int = 5) -> list[CategorySuggestion]:
    normalized = normalize_text(text)
    suggestions: list[tuple[int, CategorySuggestion]] = []
    for code, title, terms in CATEGORY_RULES:
        matched_terms = tuple(term for term in terms if normalize_text(term) in normalized)
        if matched_terms:
            suggestions.append(
                (
                    len(matched_terms),
                    CategorySuggestion(code=code, title=title, matched_terms=matched_terms),
                )
            )
    return [suggestion for _score, suggestion in sorted(suggestions, key=lambda item: item[0], reverse=True)[:limit]]


def format_suggestions(suggestions: list[CategorySuggestion]) -> str:
    return "\n".join(
        f"{index}. {suggestion.code} - {suggestion.title} ({', '.join(suggestion.matched_terms)})"
        for index, suggestion in enumerate(suggestions, start=1)
    )
