"""Identify outbound HTTP request shapes in retained source."""

from pathlib import Path
import re
import runpy

HERE = Path(__file__).resolve().parent
PROFILES = runpy.run_path(str(HERE / 'operation_fact_profiles.py'))
HTTP = runpy.run_path(str(HERE / 'prepared_facts/clew_http_source.py'))

def source_catalog(packet):
    service = packet.get('service')
    if not service or not isinstance(packet.get('sourceRanges'), dict):
        return packet
    return {**packet, 'sourceRanges': {key: value for key, value in packet['sourceRanges'].items()
                                       if isinstance(value, dict) and value.get('service', service) == service}}


def operation_entry(catalog):
    entry = catalog.get('requirement')
    entry = entry if isinstance(entry, dict) else {}
    symbol, file = entry.get('entrySymbol'), entry.get('file')
    if isinstance(symbol, str) and re.fullmatch(r'[^:]+:symbol:[0-9a-f]{16,64}', symbol):
        symbol = None
    return symbol, file


def diagnose(catalog, fragments, diagnostics):
    symbol, file = operation_entry(catalog)
    if symbol:
        HTTP['project'](fragments, symbol, file, diagnostics=diagnostics)
