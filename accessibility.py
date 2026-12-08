"""Bounded, untrusted axe-core observations; never a compliance certification."""
import re

AXE_VERSION = '4.14.1'
TAGS = ('wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa')
MAX_RULES = 30
IMPACTS = ('critical', 'serious', 'moderate', 'minor', 'unknown')


def unavailable(reason='NOT_RUN'):
    return {'state': 'NOT_RUN' if reason == 'NOT_RUN' else 'INCONCLUSIVE', 'reason': reason}


def clean_text(value, length):
    if not isinstance(value, str):
        raise ValueError('Invalid accessibility text')
    return ''.join(ch if ch.isprintable() else ' ' for ch in value)[:length]


def normalize_audit(raw, rendered):
    """Validate the worker protocol. Do not accept HTML, URLs or arbitrary fields."""
    if raw is None:
        return unavailable()
    if not isinstance(raw, dict) or raw.get('state') != 'SCANNED':
        return unavailable('SCAN_UNAVAILABLE')
    try:
        if raw.get('version') != AXE_VERSION:
            raise ValueError('Unexpected engine version')
        totals = raw['totals']
        if not isinstance(totals, dict): raise ValueError('Invalid totals')
        counts = {k: totals[k] for k in ('violations', 'incomplete', 'passes', 'inapplicable')}
        if any(type(n) is not int or not 0 <= n <= 500 for n in counts.values()) or not sum(counts.values()):
            raise ValueError('Invalid rule counts')
        out = {'state': 'SCANNED' if rendered else 'PARTIAL', 'version': AXE_VERSION, 'totals': counts}
        for group in ('violations', 'incomplete'):
            rules = raw[group]
            if not isinstance(rules, list) or len(rules) != min(counts[group], MAX_RULES):
                raise ValueError('Invalid rule list')
            seen=set(); result=[]
            for rule in rules:
                rid=rule['id']
                if not isinstance(rid,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}',rid) or rid in seen:
                    raise ValueError('Invalid rule id')
                seen.add(rid)
                impact=rule.get('impact')
                if impact is None: impact='unknown'
                if impact not in IMPACTS: raise ValueError('Invalid impact')
                nodes=rule['nodes']
                if type(nodes) is not int or not 1 <= nodes <= 100000: raise ValueError('Invalid node count')
                targets=rule['targets']
                if not isinstance(targets,list) or len(targets)>min(3,nodes): raise ValueError('Invalid selectors')
                tags=rule['criteria']
                if not isinstance(tags,list) or len(tags)>20 or any(not isinstance(t,str) or not re.fullmatch(r'wcag[0-9]{3,5}',t) for t in tags):
                    raise ValueError('Invalid criteria')
                result.append(dict(id=rid, impact=impact, help=clean_text(rule['help'],240), nodes=nodes,
                                   targets=[clean_text(t,160) for t in targets], criteria=sorted(set(tags))))
            out[group]=result
        return out
    except (KeyError, ValueError, TypeError, OverflowError):
        return unavailable('INVALID_SCAN_EVIDENCE')
