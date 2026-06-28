from __future__ import annotations

import html
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from tender_radar.models import CompanyProfile, Tender
from tender_radar.risk import analyze_tender_risks, format_risks


@dataclass(frozen=True)
class ApplicationPack:
    tender_id: int
    text: str


def build_application_pack(tender: Tender, profile: CompanyProfile) -> ApplicationPack:
    deadline = tender.end_date.date().isoformat() if tender.end_date else "n/a"
    certificates = ", ".join(profile.certificates) if profile.certificates else "Şərtlər toplusuna görə əlavə ediləcək"
    risk_text = format_risks(analyze_tender_risks(tender, profile))
    bom_preview = "\n".join(
        f"- {line.name}: {line.description[:120]} ({line.category_code or 'kod yoxdur'})"
        for line in tender.bom_lines[:5]
    ) or "- BOM/detail məlumatı tapılmadı"

    text = f"""Tender müraciət paketi

Tender: #{tender.event_id}
Ad: {tender.title}
Satınalan: {tender.buyer_name}
Son tarix: {deadline}
Link: {tender.url}

1. Portalda yoxlanmalı addımlar
- Tenderin şərtlər toplusunu portalda açın.
- İştirak haqqı və təklifin təminatı tələbini yoxlayın.
- Son təqdimetmə tarixini və təklifin qüvvədə olma müddətini yoxlayın.
- Texniki, maliyyə və ixtisas tələblərini ayrıca qeyd edin.
- Suallar üçün portal yazışmasından istifadə edin.

2. Standart sənəd paketi
- Təklif məktubu
- Qiymət cədvəli / kommersiya təklifi
- Texniki təklif və uyğunluq cədvəli
- Təchizatçı haqqında məlumat
- Oxşar işlər/mallar/xidmətlər üzrə təcrübə
- Subpodratçı məlumatı, varsa
- Birgə fəaliyyət məlumatı, varsa
- Təklifin təminatı, tələb olunubsa
- Vergi və digər icbari öhdəliklər üzrə uyğunluq arayışı, portal tələb edirsə
- Lisenziya, sertifikat, istehsalçı icazəsi və texniki pasportlar, predmetə görə

3. Təchizatçı məlumatı draftı
Şirkət adı: {profile.name}
VÖEN: {profile.voen or "doldurulmalıdır"}
Əlaqə şəxs: {profile.contact_person or "doldurulmalıdır"}
Əlaqə məlumatı: {profile.contact_details or "doldurulmalıdır"}
Bank məlumatı: {profile.bank_details or "doldurulmalıdır"}
Oxşar təcrübə: {profile.experience_summary or "doldurulmalıdır"}
Sertifikat/lisenziyalar: {certificates}

4. Tender predmetindən çıxan ilkin iş siyahısı
{bom_preview}

5. Risk və yoxlama qeydləri
{risk_text}

6. Təklif məktubu üçün draft
Satınalan təşkilata: {tender.buyer_name}

{profile.name} olaraq #{tender.event_id} nömrəli "{tender.title}" satınalması üzrə şərtlər toplusunda göstərilən tələbləri qəbul etdiyimizi bildirir və təklifimizi təqdim edirik. Təklifimiz texniki və maliyyə hissələrindən, tələb olunan ixtisas və təsdiqedici sənədlərdən ibarətdir.

Təchizatçı məlumatı: VÖEN {profile.voen or "___"}, əlaqə şəxs {profile.contact_person or "___"}, əlaqə {profile.contact_details or "___"}.

7. Texniki uyğunluq cədvəli şablonu
Tələb | Təklifimiz | Uyğunluq | Qeyd
--- | --- | --- | ---
Şərtlər toplusundan tələb 1 | Şirkətin cavabı | Uyğundur/Uyğun deyil | Sənəd/link
Şərtlər toplusundan tələb 2 | Şirkətin cavabı | Uyğundur/Uyğun deyil | Sənəd/link

8. Qiymət cədvəli şablonu
Sıra | Mal/iş/xidmət | Miqdar | Vahid qiymət | Cəmi | Qeyd
--- | --- | --- | --- | --- | ---
1 | ... | ... | ... | ... | ...

Qeyd: Bu avtomatik hazırlıq checklist-dir. Yekun sənəd paketi mütləq həmin tenderin şərtlər toplusuna uyğunlaşdırılmalıdır."""
    return ApplicationPack(tender_id=tender.event_id, text=text)


def build_application_docx(tender: Tender, profile: CompanyProfile, output_dir: str | Path) -> Path:
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    filename = f"tender_{tender.event_id}_application_pack.docx"
    target = output_path / filename
    pack = build_application_pack(tender, profile)

    paragraphs = []
    for raw_line in pack.text.splitlines():
        line = raw_line.strip()
        if not line:
            paragraphs.append(_paragraph(""))
        elif line.startswith("Tender müraciət paketi"):
            paragraphs.append(_paragraph(line, style="title"))
        elif re.match(r"^[1-8]\. ", line):
            paragraphs.append(_paragraph(line, style="heading"))
        elif line.startswith("- "):
            paragraphs.append(_paragraph(line[2:], style="bullet"))
        else:
            paragraphs.append(_paragraph(line))

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {''.join(paragraphs)}
    <w:sectPr>
      <w:pgSz w:w="12240" w:h="15840"/>
      <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>"""
    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:sz w:val="22"/></w:rPr>
    <w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr>
  </w:style>
</w:styles>"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("word/_rels/document.xml.rels", doc_rels)
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/styles.xml", styles_xml)
    return target


def _paragraph(text: str, style: str = "body") -> str:
    escaped = html.escape(text)
    if style == "title":
        ppr = '<w:pPr><w:spacing w:after="240"/></w:pPr>'
        rpr = '<w:rPr><w:b/><w:sz w:val="36"/><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/></w:rPr>'
    elif style == "heading":
        ppr = '<w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr>'
        rpr = '<w:rPr><w:b/><w:sz w:val="26"/><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/></w:rPr>'
    elif style == "bullet":
        ppr = '<w:pPr><w:ind w:left="360" w:hanging="180"/><w:spacing w:after="80"/></w:pPr>'
        rpr = '<w:rPr><w:sz w:val="22"/><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/></w:rPr>'
        escaped = f"• {escaped}"
    else:
        ppr = '<w:pPr><w:spacing w:after="100"/></w:pPr>'
        rpr = '<w:rPr><w:sz w:val="22"/><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/></w:rPr>'
    return f"<w:p>{ppr}<w:r>{rpr}<w:t xml:space=\"preserve\">{escaped}</w:t></w:r></w:p>"
