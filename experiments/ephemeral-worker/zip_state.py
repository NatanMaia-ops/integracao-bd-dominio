"""D215-08: strict synthetic state format; persistence not yet connected."""

import json
import re


def _valid(state):
    if type(state) is not dict or set(state) != {'version', 'status', 'run_id'}:
        raise ValueError('invalid state')
    if type(state['version']) is not int or state['version'] != 1:
        raise ValueError('invalid state')
    status, ident = state['status'], state['run_id']
    if status == 'idle' and ident is None:
        return dict(state)
    if status == 'running' and type(ident) is str and re.fullmatch('[0-9a-f]{32}', ident):
        return dict(state)
    raise ValueError('invalid state')


def decode(raw):
    if type(raw) is not bytes or len(raw) > 1024:
        raise ValueError('invalid state')
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate key')
                result[key] = value
            return result
        return _valid(json.loads(raw, object_pairs_hook=unique))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ValueError('invalid state') from None


def encode(state):
    return json.dumps(_valid(state), sort_keys=True, separators=(',', ':')).encode('ascii')


def begin(state, run_id):
    if _valid(state)['status'] != 'idle':
        raise ValueError('blocked')
    return _valid({'version': 1, 'status': 'running', 'run_id': run_id})


def finish(state, run_id):
    current = _valid(state)
    if current['status'] != 'running' or current['run_id'] != run_id:
        raise ValueError('blocked')
    return {'version': 1, 'status': 'idle', 'run_id': None}
