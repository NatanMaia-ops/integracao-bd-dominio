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

from integracao_bd_dominio.limits import ReportLimitError, data_limits
from integracao_bd_dominio.report_rules import vacation_group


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


def _date(value):
    return value.strftime("%d/%m/%Y") if hasattr(value, "strftime") else _text(value)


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
    last_sync,
    update_state,
    demo,
    unknown_employee_count=0,
):
    """Retorna bytes PDF; nenhuma informação de pessoas é registrada em disco."""
    if kind not in {"vacations", "asos"}:
        raise ValueError("Relatório inválido")
    if len(rows) > data_limits().pdf_rows:
        raise ReportLimitError("Quantidade de registros excede o limite do PDF")
    font = _font()
    styles = getSampleStyleSheet()
    normal = ParagraphStyle(
        "IBDNormal", parent=styles["Normal"], fontName=font, fontSize=8, leading=11
    )
    title = ParagraphStyle(
        "IBDTitle",
        parent=normal,
        fontSize=16,
        leading=20,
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
        topMargin=28,
        bottomMargin=28,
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
            f"Gerado em: {_date(generated_at)} | Última sincronização: {_text(last_sync or 'Nunca')}",
            normal,
        ),
        Paragraph(f"Estado da atualização: {_text(update_state)}", normal),
    ]
    if demo:
        story.append(Paragraph("DEMONSTRAÇÃO - DADOS FICTÍCIOS", heading))
    if kind == "asos" and unknown_employee_count:
        story.append(
            Paragraph(
                _text(
                    f"Classificação funcional pendente para {unknown_employee_count} funcionário(s) "
                    "no conjunto de empresas consultado; "
                    "ASOs vencidos desses vínculos não entram no indicador de vencidos."
                ),
                heading,
            )
        )
    if update_state in {
        "Dados desatualizados",
        "Ainda não importado",
        "Divergência de relógio",
    }:
        story.append(Paragraph(_text(update_state).upper(), heading))
    story.append(Spacer(1, 12))
    if not rows:
        story.append(Paragraph("Nenhum registro para os filtros selecionados.", normal))
    else:
        groups = (
            [(None, rows)]
            if kind == "asos"
            else [
                (label, [row for row in rows if vacation_group(row) == label])
                for label in (
                    "Programadas",
                    "Usufruto não classificado",
                )
            ]
        )
        for label, group_rows in groups:
            if not group_rows:
                continue
            if label:
                story.append(Paragraph(label, heading))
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
                    "Dias disponíveis",
                ]
                if kind == "vacations"
                else [
                    "Empresa",
                    "Funcionário",
                    "Tipo de ASO",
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
                        row["employee"],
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
                        "Não calculado",
                    ]
                else:
                    values = [
                        row["company"],
                        row["employee"],
                        row.get("type"),
                        _date(row.get("expiration"))
                        if row.get("expiration")
                        else "Informação ausente",
                        row["status"],
                        row.get("functional_status") or "desconhecida",
                    ]
                data.append([Paragraph(_text(value), normal) for value in values])
            widths = (
                [80, 90, 110, 80, 75, 70, 75, 105, 65]
                if kind == "vacations"
                else [120, 140, 120, 100, 130, 120]
            )
            table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")),
                        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#bdc8d6")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.extend([table, Spacer(1, 12)])
    doc.build(story)
    return buffer.getvalue()
