"""Legibilidade de férias com dados exclusivamente sintéticos."""
from copy import deepcopy
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
import os

from pypdf import PdfReader
from integracao_bd_dominio.demo_data import DemoSource
from integracao_bd_dominio.pdf_reports import render_report


def test_vacation_codes_long_names_and_multipage():
    original = DemoSource().vacations()[0]
    rows = []
    for index in range(60):
        row = deepcopy(original)
        row['employee'] = f'Pessoa Sintetica {index:03d} Nome Composto Exemplo Prolongado'
        row['status'] = 'Informação ausente'
        row['original_status'] = 'CODIGO_ZERO' if index % 2 == 0 else 'CODIGO_CINCO'
        rows.append(row)
    pdf = render_report('vacations', rows, generated_at=datetime.now(UTC),
                        last_sync=None, update_state='Demonstração', demo=True)
    reader = PdfReader(BytesIO(pdf))
    assert len(reader.pages) > 1
    text = '\n'.join(page.extract_text() for page in reader.pages)
    assert text.count('CODIGO_ZERO') == 30
    assert text.count('CODIGO_CINCO') == 30
    assert all(f'Pessoa Sintetica {index:03d}' in text for index in range(60))
    flattened = ' '.join(text.split())
    assert 'Situação original' in flattened and 'Prazo concessivo' in flattened
    assert all('Funcionário' in page.extract_text() for page in reader.pages[1:])
    output = os.environ.get('H081_PDF_OUTPUT')
    if output:
        with Path(output).open('xb') as stream:
            stream.write(pdf)
