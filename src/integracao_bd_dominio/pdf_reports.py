"""Relatórios PDF em memória, com texto tratado como conteúdo literal."""

from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from integracao_bd_dominio.aso_types import type_label
from integracao_bd_dominio.company_identity import company_label, format_cnpj
from integracao_bd_dominio.limits import ReportLimitError, data_limits
from integracao_bd_dominio.provenance import (
    aso_readiness_text,
    ReportMetadata,
    SourceKind,
    freshness_text,
    provenance_text,
    format_brasilia,
    sync_text,
    resolve_metadata,
    source_text,
)
from integracao_bd_dominio.report_rules import vacation_group

_UNSET = object()


def _font():
    candidates = (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            if "IBDUnicode" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("IBDUnicode", str(candidate)))
            return "IBDUnicode"
    raise RuntimeError("Fonte Unicode necessária para exportar PDF")


def _text(value):
    return escape("Informação ausente" if value is None else str(value), quote=True)


def _company_cell(row):
    """Nome, CNPJ formatado e código Domínio em linhas separadas (CNPJ ausente é dito, não inventado)."""
    cnpj = format_cnpj(row.get("company_cnpj")) or "não informado"
    code = row.get("company_id")
    return (_text(row["company"]) + "<br/>CNPJ " + _text(cnpj)
            + ("" if code is None else "<br/>Domínio " + _text(code)))


def _date(value):
    return value.strftime("%d/%m/%Y") if hasattr(value, "strftime") else _text(value)


def _timestamp(value):
    return format_brasilia(value)


def _original_days(row):
    values = (
        row.get("days_entitled"),
        row.get("days_taken"),
        row.get("days_bonus"),
    )
    return " / ".join(
        "Informação ausente" if value is None else str(value) for value in values
    )


def render_report(
    kind,
    rows,
    *,
    generated_at: datetime,
    last_sync=_UNSET,
    update_state=_UNSET,
    demo=_UNSET,
    metadata: ReportMetadata | None = None,
    unknown_employee_count=0,
    filters=(),
    grouped_by_company=False,
):
    """Retorna bytes PDF; nenhuma informação de pessoas é registrada em disco."""
    if kind not in {"vacations", "asos"}:
        raise ValueError("Relatório inválido")
    if len(rows) > data_limits().pdf_rows:
        raise ReportLimitError("Quantidade de registros excede o limite do PDF")
    legacy = (last_sync, update_state, demo)
    if metadata is not None:
        if not isinstance(metadata, ReportMetadata) or any(value is not _UNSET for value in legacy):
            raise ValueError("Metadados de relatório contraditórios")
    else:
        if (
            any(value is _UNSET for value in legacy)
            or type(demo) is not bool
            or (last_sync is not None and type(last_sync) is not str)
            or type(update_state) is not str
            or update_state not in {
                "Demonstração", "Atualizado", "Dados desatualizados",
                "Ainda não importado", "Divergência de relógio",
            }
            or (demo and (last_sync is not None or update_state != "Demonstração"))
            or (not demo and update_state == "Demonstração")
        ):
            raise ValueError("Metadados legados inválidos ou contraditórios")
        # Os argumentos antigos não identificam um snapshot nem autenticam sua origem.
        metadata = resolve_metadata(
            SourceKind.CUSTOM, None, None, now=generated_at.astimezone()
        )
    font = _font()
    styles = getSampleStyleSheet()
    normal = ParagraphStyle(
        "IBDNormal", parent=styles["Normal"], fontName=font, fontSize=8, leading=11, textColor=colors.HexColor('#25364c')
    )
    title = ParagraphStyle(
        "IBDTitle",
        parent=normal,
        fontSize=18,
        leading=24,
        textColor=colors.HexColor("#163a68"),
    )
    heading = ParagraphStyle(
        "IBDHeading",
        parent=normal,
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#163a68"),
    )
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=30,
        rightMargin=30,
        topMargin=48,
        bottomMargin=36,
    )
    story = [
        Paragraph(
            "Relatório consolidado de férias"
            if kind == "vacations"
            else "Relatório consolidado de ASOs",
            title,
        ),
        Spacer(1, 8),
        Paragraph(
            f"Relatório emitido em: {_text(format_brasilia(generated_at))}",
            normal,
        ),
        Paragraph(f"Fonte: {_text(source_text(metadata.source))}", normal),
        Paragraph(_text(provenance_text(metadata)), heading),
        Paragraph(
            "Geração do conjunto de dados: " + _text(_timestamp(
                metadata.snapshot.generated_at if metadata.snapshot else None
            )), normal,
        ),
        Paragraph(
            "Última atualização dos dados: " + _text(_timestamp(
                metadata.snapshot.imported_at if metadata.snapshot else None
            )), normal,
        ),
        Paragraph(f"Atualização: {_text(freshness_text(metadata.freshness))}", normal),
        Paragraph(_text(sync_text(metadata)), normal),
    ]
    if filters:
        story.append(Paragraph('Filtros aplicados: ' + _text(' | '.join(filters)), normal))
    if metadata.generation_stale:
        story.append(Paragraph("A geração do conjunto de dados está fora da janela de atualização; as informações podem estar desatualizadas.", heading))
    if kind == "asos":
        story.append(Paragraph(_text(aso_readiness_text(metadata)), heading))
    if kind == "asos" and unknown_employee_count:
        story.append(
            Paragraph(
                _text(
                    f"Classificação funcional pendente para {unknown_employee_count} funcionário(s) "
                    "no conjunto de empresas consultado; "
                    "os ASOs desses vínculos não entram no relatório operacional, "
                    "que pode estar incompleto até a classificação ser concluída."
                ),
                heading,
            )
        )
    story.append(Spacer(1, 12))
    if not rows:
        story.append(Paragraph("Nenhum registro para os filtros selecionados.", normal))
    else:
        if kind == "asos" and grouped_by_company:
            groups_by_company: dict[int, tuple[str, list[dict]]] = {}
            for row in rows:
                cid = row["company_id"]
                if cid not in groups_by_company:
                    groups_by_company[cid] = (
                        company_label({
                            "id": cid,
                            "name": row.get("company", ""),
                            "cnpj": row.get("company_cnpj"),
                        }),
                        [],
                    )
                groups_by_company[cid][1].append(row)
            groups = list(groups_by_company.values())
        elif kind == "asos":
            groups = [(None, rows)]
        else:
            groups = [
                (label, [row for row in rows if vacation_group(row) == label])
                for label in (
                    "Programadas",
                    "Usufruto não classificado",
                )
            ]
        for label, group_rows in groups:
            if not group_rows:
                continue
            if label:
                story.append(Paragraph(_text(label), heading))
            headers = (
                [
                    "Empresa",
                    "Funcionário",
                    "Período aquisitivo",
                    "Prazo concessivo",
                    "Situação",
                    "Situação original",
                    "Programação",
                    "Dias (direito / gozados / abono)",
                    "Dias proporcionais",
                    "Dias disponíveis",
                ]
                if kind == "vacations"
                else [
                    "Empresa",
                    "Funcionário",
                    "Tipo de ASO",
                    "Realização",
                    "Vencimento",
                    "Situação",
                    "Situação funcional",
                ]
            )
            data = [[Paragraph(_text(item), normal) for item in headers]]
            for row in group_rows:
                if kind == "vacations":
                    values = [
                        row["company"],
                        row["employee"] + (" — Situação funcional não confirmada" if row.get("functional_status") in (None, "desconhecida") else ""),
                        f"{_date(row.get('period_start'))} a {_date(row.get('period_end'))}",
                        _date(row.get("deadline"))
                        if row.get("deadline")
                        else "Informação ausente",
                        row["status"],
                        row.get("original_status")
                        if row.get("original_status") is not None
                        else "Código não informado",
                        row.get("programming") or "Não disponível",
                        _original_days(row),
                        row.get("proportional_days") if row.get("proportional_days") is not None else "Não calculado",
                        row.get("days_remaining") if row.get("days_remaining") is not None else "Não calculado",
                    ]
                else:
                    values = [
                        row["company"],
                        row["employee"],
                        type_label(row.get("type")),
                        _date(row.get("exam_date"))
                        if row.get("exam_date")
                        else "Informação ausente",
                        _date(row.get("expiration"))
                        if row.get("expiration")
                        else "Informação ausente",
                        row["status"],
                        row.get("functional_status") or "desconhecida",
                    ]
                data.append([Paragraph(_company_cell(row), normal)]
                            + [Paragraph(_text(value), normal) for value in values[1:]])
            widths = (
                [124, 104, 80, 62, 58, 78, 56, 80, 60, 60]
                if kind == "vacations"
                else [148, 128, 104, 78, 78, 112, 94]
            )
            table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e7eff9")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor('#f7f9fc')]),
                        ("LINEBELOW", (0, 0), (-1, 0), 0.7, colors.HexColor("#aebed1")),
                        ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#e2e8f0")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 7),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ]
                )
            )
            story.extend([table, Spacer(1, 12)])
    def page_chrome(canvas, document):
        canvas.saveState()
        canvas.setFillColor(colors.HexColor('#031c4d'))
        canvas.setFont(font, 9)
        canvas.drawString(30, document.pagesize[1] - 26, 'CONTINUS  |  Relatórios')
        canvas.setStrokeColor(colors.HexColor('#cbd5e1'))
        canvas.line(30, document.pagesize[1] - 32, document.pagesize[0] - 30, document.pagesize[1] - 32)
        canvas.setFont(font, 8)
        canvas.drawRightString(document.pagesize[0] - 30, 18, f'Página {document.page}')
        canvas.restoreState()
    doc.build(story, onFirstPage=page_chrome, onLaterPages=page_chrome)
    return buffer.getvalue()
