#!/usr/bin/env python3
"""A-02 polarity check: fact gate, extraction, CBMC runner and verdict (scratch research tool).

Deterministic and offline; no AI and no network.

Pipeline for one run:
  1. extract   the GPIO definition and the read macro verbatim from a board header; each must be
               defined exactly once, unconditionally, on one line (otherwise UNKNOWN).
  2. fact gate the sidecar must state the signal's pin, active_level with a non-empty active_level_source,
               and external_pull: up with a non-empty external_pull_source; the extracted GPIO definition
               must be a plain OR of tokens with GPIO_INPUT and GPIO_FLOAT, no GPIO_PULLDOWN, on the
               sidecar's pin (otherwise UNKNOWN, CBMC not run).
               Identifiers are opaque keys: the gate never looks at their spelling ('_n', 'OC') and
               never reads the read macro's body (the '!').
  3. harness   gen_harness.py pastes both definitions and property.c verbatim, sets FAULT_LEVEL.
  4. CBMC      property pass (--unwinding-assertions --trace) and reachability pass (--cover cover);
               a failing A02-P1a/A02-P1b without a trace is rerun alone with --property.
  5. verdict   PROVEN only with every property SUCCESS and both cover goals satisfied; VIOLATED only
               when A02-P1a and/or A02-P1b fail, nothing else fails, and each failing property has a
               trace giving the pin level, the read value and the macro value; anything else is UNKNOWN.

Usage:
  a02check.py --board-header H --sidecar Y --signal S --gpio-macro G --read-macro R --out DIR [--label L]
Exit code: 0 PROVEN, 1 VIOLATED, 2 UNKNOWN.
"""
import argparse
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))

CBMC = 'cbmc'
CBMC_TIMEOUT_S = 300
CBMC_PROPERTY_FLAGS = ['--arch', 'arm', '--unwinding-assertions', '--bounds-check', '--pointer-check',
                       '--div-by-zero-check', '--signed-overflow-check', '--undefined-shift-check', '--trace']
CBMC_COVER_FLAGS = ['--arch', 'arm', '--cover', 'cover']

LEVELS = {'low': 0, 'high': 1}
MODE_TOKENS = ('GPIO_INPUT', 'GPIO_OUTPUT', 'GPIO_ALT', 'GPIO_ANALOG')
PULL_TOKENS = ('GPIO_FLOAT', 'GPIO_PULLUP', 'GPIO_PULLDOWN')
TOKEN_RE = re.compile(r'GPIO_(?:INPUT|OUTPUT|ALT|ANALOG|FLOAT|PULLUP|PULLDOWN|PORT[A-K]|PIN(?:1[0-5]|[0-9]))')
IDENT = r'[A-Za-z_][A-Za-z0-9_]*'
PIN_RE = re.compile(r'P([A-K])(1[0-5]|[0-9])')

MODEL_ASSUMPTIONS = [
    'px4_arch_gpioread returns 1 for a high pin and 0 for a low pin: it is #defined to stm32_gpioread '
    '(platforms/nuttx/src/px4/stm/stm32_common/include/px4_arch/micro_hal.h:101, PX4 e48509bc), which returns '
    '(IDR & (1 << pin)) != 0 (arch/arm/src/stm32h7/stm32_gpio.c:485-508, NuttX ddeffa14). Modelled in the '
    'harness from that definition; the NuttX code itself is not verified.',
    'stm32_gpioread does not take its "return 0" path for PF13: fmu-v6x selects STM32H753II '
    '(boards/px4/fmu-v6x/nuttx-config/nsh/defconfig:69), which selects STM32H7_IO_CONFIG_I (STM32H7_NGPIO = 9) '
    'and STM32H7_HAVE_GPIOF (NuttX ddeffa14, arch/arm/src/stm32h7/Kconfig, arch/arm/include/stm32h7/chip.h).',
    'The IDR bit equals the electrical level at the pin, sampled once per read; the macro reads the pin once '
    '(checked by A02-M2).',
    'CBMC --arch arm (32-bit, little-endian) stands in for the Cortex-M7 data model.',
    'Scope: the value of this macro only; not the code that consumes it (src/drivers/adc/board_adc/ADC.cpp:300), '
    'and not whether board init applies this pin definition at run time (PX4_GPIO_INIT_LIST, init.cpp:178).',
]


# ---------------------------------------------------------------- extraction

@dataclass
class Extraction:
    reasons: list = field(default_factory=list)
    gpio_define: str = None      # raw line, verbatim
    gpio_code: str = None        # same line with comments blanked
    gpio_line: int = None
    read_define: str = None
    read_line: int = None


def blank_comments(text):
    """Replace C comments with spaces (newlines kept), leaving string and char literals intact."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out.append(''.join('\n' if ch == '\n' else ' ' for ch in text[i:j]))
            i = j
        elif text.startswith('//', i):
            j = text.find('\n', i)
            j = n if j < 0 else j
            out.append(' ' * (j - i))
            i = j
        elif c in '"\'':
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                j += 2 if text[j] == '\\' else 1
            j = min(j + 1, n)
            out.append(text[i:j])
            i = j
        else:
            out.append(c)
            i += 1
    return ''.join(out)


DIRECTIVE_RE = re.compile(r'^\s*#\s*(if|ifdef|ifndef|elif|else|endif|define|undef)\b\s*(.*)$')


def extract(text, gpio_macro, read_macro):
    ext = Extraction()
    raw_lines = text.split('\n')
    code_lines = blank_comments(text).split('\n')
    depth = 0
    found = {gpio_macro: [], read_macro: []}
    for idx, code in enumerate(code_lines):
        m = DIRECTIVE_RE.match(code)
        if not m:
            continue
        kind, rest = m.group(1), m.group(2)
        if kind in ('if', 'ifdef', 'ifndef'):
            depth += 1
        elif kind == 'endif':
            depth -= 1
            if depth < 0:
                ext.reasons.append('unbalanced #endif at line %d' % (idx + 1))
                depth = 0
        elif kind in ('define', 'undef'):
            nm = re.match(IDENT, rest)
            name = nm.group(0) if nm else None
            if name in found:
                if kind == 'undef':
                    ext.reasons.append('#undef %s at line %d' % (name, idx + 1))
                else:
                    found[name].append((idx, depth, rest[len(name):]))
    if depth != 0:
        ext.reasons.append('unbalanced conditional directives (depth %d at end of file)' % depth)
    for name in (gpio_macro, read_macro):
        hits = found[name]
        if len(hits) != 1:
            ext.reasons.append('%d definitions of %s found; expected exactly 1' % (len(hits), name))
            continue
        idx, d, after = hits[0]
        raw = raw_lines[idx].rstrip('\r')
        if d != 0:
            ext.reasons.append('%s is defined inside a conditional block (line %d); a static extraction '
                               'cannot tell which branch is compiled' % (name, idx + 1))
            continue
        if raw.rstrip().endswith('\\'):
            ext.reasons.append('%s uses a line continuation (line %d); not handled' % (name, idx + 1))
            continue
        if after.startswith('('):
            ext.reasons.append('%s is a function-like macro (line %d); not handled' % (name, idx + 1))
            continue
        if name == gpio_macro:
            ext.gpio_define, ext.gpio_code, ext.gpio_line = raw, code_lines[idx], idx + 1
        else:
            ext.read_define, ext.read_line = raw, idx + 1
    return ext


# ---------------------------------------------------------------- fact gate

@dataclass
class Gate:
    reasons: list = field(default_factory=list)
    checked_facts: list = field(default_factory=list)
    fault_level: int = None
    active_level: str = None
    pin: str = None
    port_index: int = None
    pin_index: int = None
    tokens: list = field(default_factory=list)
    status: str = None
    active_level_source: str = None
    external_pull_source: str = None
    pin_config_ok: bool = False
    fault_meaning: str = None
    sidecar_assumptions: list = field(default_factory=list)


def fact_gate(sidecar, signal, ext):
    g = Gate()
    entry = None
    if not isinstance(sidecar, dict) or not isinstance(sidecar.get('signals'), dict):
        g.reasons.append("sidecar is not a mapping with a 'signals' mapping")
    else:
        entry = sidecar['signals'].get(signal)
        if not isinstance(entry, dict):
            g.reasons.append('missing hardware fact: sidecar entry for %s' % signal)
            entry = None
    if entry is not None:
        pin = entry.get('pin')
        if pin is None:
            g.reasons.append('missing hardware fact: pin of %s' % signal)
        elif not (isinstance(pin, str) and PIN_RE.fullmatch(pin)):
            g.reasons.append('invalid hardware fact: pin of %s is %r; expected P<port A-K><pin 0-15>' % (signal, pin))
        else:
            pm = PIN_RE.fullmatch(pin)
            g.pin, g.port_index, g.pin_index = pin, ord(pm.group(1)) - ord('A'), int(pm.group(2))
        level = entry.get('active_level')
        if level is None:
            g.reasons.append('missing hardware fact: electrical polarity of %s (%s)'
                             % (signal, g.pin if g.pin else 'pin not stated'))
        elif not (isinstance(level, str) and level in LEVELS):
            g.reasons.append("invalid hardware fact: active_level of %s is %r; expected 'low' or 'high'"
                             % (signal, level))
        else:
            g.active_level, g.fault_level = level, LEVELS[level]
        label = '%s (%s)' % (signal, g.pin if g.pin else 'pin not stated')
        if level is not None:
            src = _source(entry.get('active_level_source'))
            if src is None:
                g.reasons.append('unsourced hardware fact: active_level of %s has no source' % label)
            else:
                g.active_level_source = src
        pull = entry.get('external_pull')
        if pull is None:
            g.reasons.append('missing hardware fact: external pull-up on %s' % label)
        elif pull != 'up':
            g.reasons.append("invalid hardware fact: external_pull of %s is %r; the check needs 'up' (an external "
                             "pull-up on a GPIO_FLOAT input)" % (label, pull))
        else:
            src = _source(entry.get('external_pull_source'))
            if src is None:
                g.reasons.append('unsourced hardware fact: external_pull of %s has no source' % label)
            else:
                g.external_pull_source = src
        st = entry.get('status')
        g.status = st if isinstance(st, str) else None
        fm = entry.get('fault_meaning')
        g.fault_meaning = fm if isinstance(fm, str) else None
        asm = entry.get('assumptions')
        if isinstance(asm, list):
            g.sidecar_assumptions = [a for a in asm if isinstance(a, str)]
    g.reasons.extend(ext.reasons)
    if ext.gpio_define is not None:
        _pin_config(g, ext)
    if not g.reasons and g.pin_config_ok and g.external_pull_source and g.active_level_source:
        # Only what was checked: the code's pin configuration, and that the sidecar states the facts with a source.
        g.checked_facts.append('%s configured as GPIO_INPUT|GPIO_FLOAT (no internal pull); external pull-up stated '
                               'in sidecar (source: %s)' % (g.pin, g.external_pull_source))
        g.checked_facts.append('active_level %s stated in sidecar (source: %s)' % (g.active_level, g.active_level_source))
    return g


def _source(v):
    """A source must be a non-empty string; returns it stripped, or None."""
    return v.strip() if isinstance(v, str) and v.strip() else None


def _pin_config(g, ext):
    """Precondition on the extracted GPIO definition: GPIO_INPUT|GPIO_FLOAT, no GPIO_PULLDOWN, sidecar pin."""
    body = ext.gpio_code.strip()
    body = re.sub(r'^#\s*define\s+' + IDENT, '', body).strip()
    pm = re.fullmatch(r'\(\s*(.*?)\s*\)', body)
    inner = pm.group(1) if pm else body
    where = 'the pin definition (line %d)' % ext.gpio_line
    if not re.fullmatch(IDENT + r'(?:\s*\|\s*' + IDENT + r')*', inner):
        g.reasons.append('%s is not a plain OR of tokens: %r' % (where, body))
        return
    toks = re.findall(IDENT, inner)
    g.tokens = toks
    bad = [t for t in toks if not TOKEN_RE.fullmatch(t)]
    if bad:
        g.reasons.append('unrecognised token(s) %s in %s; only GPIO mode, pull, port and pin tokens are checked'
                         % (', '.join(bad), where))
        return
    label = g.pin if g.pin else 'the pin'
    before = len(g.reasons)
    modes = sorted(set(t for t in toks if t in MODE_TOKENS))
    if modes != ['GPIO_INPUT']:
        g.reasons.append('%s not configured as an input: mode tokens %s in %s; expected GPIO_INPUT'
                         % (label, modes if modes else 'none', where))
    pulls = sorted(set(t for t in toks if t in PULL_TOKENS))
    if 'GPIO_PULLDOWN' in pulls:
        g.reasons.append('%s has GPIO_PULLDOWN (internal pull-down) in %s, which conflicts with the external '
                         'pull-up the check relies on' % (label, where))
    elif pulls != ['GPIO_FLOAT']:
        g.reasons.append('pull tokens %s in %s; only GPIO_INPUT|GPIO_FLOAT is in the checked set'
                         % (pulls if pulls else 'none', where))
    ports = sorted(set(t for t in toks if t.startswith('GPIO_PORT')))
    pins = sorted(set(t for t in toks if t.startswith('GPIO_PIN')))
    if len(ports) != 1 or len(pins) != 1:
        g.reasons.append('%s needs exactly one port and one pin token; found %s %s' % (where, ports, pins))
    elif g.pin is not None:
        code_pin = 'P%s%d' % (ports[0][-1], int(pins[0][len('GPIO_PIN'):]))
        if code_pin != g.pin:
            g.reasons.append('pin mismatch: sidecar states %s, %s encodes %s' % (g.pin, where, code_pin))
    if len(g.reasons) == before and g.pin is not None:
        g.pin_config_ok = True


# ---------------------------------------------------------------- verdict

RESULT_RE = re.compile(r'^\[(?P<id>[^\]]+)\] (?:line \d+ )?(?P<desc>.*): (?P<status>SUCCESS|FAILURE|UNKNOWN|ERROR)\s*$',
                       re.M)
COVER_RE = re.compile(r'^\[(?P<id>[^\]]+)\] .*: (?P<status>SATISFIED|FAILED)\s*$', re.M)
TRACE_VARS = ('a02_idr', 'a02_pin_level', 'a02_read_value', 'a02_macro_value')
PROPERTY_TAGS = ('A02-P1a', 'A02-P1b')   # P1a catches missed faults, P1b catches false alarms


@dataclass
class Decision:
    verdict: str
    reason: str = ''
    n_props: int = 0
    n_cover: int = 0
    failed: list = field(default_factory=list)    # tags of failing A02-P1a / A02-P1b, in that order
    traces: dict = field(default_factory=dict)    # tag -> {variable: value}
    trace_source: dict = field(default_factory=dict)  # tag -> 'property pass' or '--property <id>'


def _tag(desc):
    return desc.split(':', 1)[0].strip()


def trace_values(out, prop_id):
    """Values of TRACE_VARS in the trace CBMC printed for prop_id, or None if there is no such trace."""
    start = out.find('Trace for %s:' % prop_id)
    if start < 0:
        return None
    block = out[start:]
    end = block.find('Violated property:')
    block = block[:end] if end >= 0 else block
    vals = {}
    for m in re.finditer(r'^\s+(' + '|'.join(TRACE_VARS) + r')=(\S+)', block, re.M):
        vals[m.group(1)] = m.group(2)
    return vals


def failing_without_trace(out_prop):
    """CBMC ids of failing A02-P1a / A02-P1b properties that have no trace in out_prop."""
    ids = []
    for m in RESULT_RE.finditer(out_prop):
        if _tag(m.group('desc')) in PROPERTY_TAGS and m.group('status') == 'FAILURE':
            if trace_values(out_prop, m.group('id')) is None:
                ids.append(m.group('id'))
    return ids


def decide(rc_prop, out_prop, rc_cov, out_cov, extra_traces=None):
    """Map CBMC output to a verdict. extra_traces: CBMC id -> output of a per-property (--property) run."""
    extra_traces = extra_traces or {}
    if rc_prop not in (0, 10):
        return Decision('UNKNOWN', 'CBMC property pass exit code %s' % rc_prop)
    results = [m.groupdict() for m in RESULT_RE.finditer(out_prop)]
    props = {}
    for tag in PROPERTY_TAGS:
        hits = [r for r in results if _tag(r['desc']) == tag]
        if len(hits) != 1:
            return Decision('UNKNOWN', '%s found %d times in the CBMC results' % (tag, len(hits)))
        props[tag] = hits[0]
    others = [r for r in results if r not in props.values()]
    unwind = [r for r in others if '.unwind.' in r['id'] or 'unwinding assertion' in r['desc']]
    if any(r['status'] != 'SUCCESS' for r in unwind):
        return Decision('UNKNOWN', 'incomplete unwinding: %s' % [r['id'] for r in unwind if r['status'] != 'SUCCESS'])
    bad = [r for r in others if r['status'] != 'SUCCESS']
    if bad:
        return Decision('UNKNOWN', 'property other than A02-P1a/A02-P1b not SUCCESS (model or harness issue): %s'
                        % ['%s %s: %s' % (r['id'], r['desc'], r['status']) for r in bad])
    statuses = [props[t]['status'] for t in PROPERTY_TAGS]
    if any(s not in ('SUCCESS', 'FAILURE') for s in statuses):
        return Decision('UNKNOWN', 'A02-P1a/A02-P1b status %s' % statuses)
    if rc_prop == 0:
        if statuses != ['SUCCESS', 'SUCCESS'] or 'VERIFICATION SUCCESSFUL' not in out_prop:
            return Decision('UNKNOWN', 'CBMC exit 0 without VERIFICATION SUCCESSFUL and A02-P1a/A02-P1b SUCCESS')
        if rc_cov != 0:
            return Decision('UNKNOWN', 'CBMC reachability pass exit code %s' % rc_cov)
        goals = [m.groupdict() for m in COVER_RE.finditer(out_cov)]
        if len(goals) != 2 or any(gl['status'] != 'SATISFIED' for gl in goals) or '** 2 of 2 covered' not in out_cov:
            return Decision('UNKNOWN', 'reachability pass: both pin levels must be reachable; got %s'
                            % [gl['status'] for gl in goals])
        return Decision('PROVEN', n_props=len(results), n_cover=len(goals))
    # rc_prop == 10
    failed = [t for t in PROPERTY_TAGS if props[t]['status'] == 'FAILURE']
    if not failed or 'VERIFICATION FAILED' not in out_prop:
        return Decision('UNKNOWN', 'CBMC exit 10 without an A02-P1a/A02-P1b FAILURE')
    d = Decision('VIOLATED', n_props=len(results), failed=failed,
                 n_cover=len(list(COVER_RE.finditer(out_cov))))
    for tag in failed:
        pid = props[tag]['id']
        vals, src = trace_values(out_prop, pid), 'property pass'
        if vals is None and pid in extra_traces:
            vals, src = trace_values(extra_traces[pid], pid), '--property %s' % pid
        if vals is None:
            return Decision('UNKNOWN', 'no trace for %s (%s)' % (pid, tag))
        if not all(v in vals for v in ('a02_pin_level', 'a02_read_value', 'a02_macro_value')):
            return Decision('UNKNOWN', 'counterexample values for %s not found in the trace: %s' % (tag, vals))
        d.traces[tag], d.trace_source[tag] = vals, src
    return d


# ---------------------------------------------------------------- driver

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        h.update(f.read())
    return h.hexdigest()


def _load_generator():
    spec = importlib.util.spec_from_file_location('gen_harness', os.path.join(HERE, 'gen_harness.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tool_versions():
    import yaml
    try:
        cv = subprocess.run([CBMC, '--version'], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        cv = 'unavailable (%s)' % e
    return 'cbmc %s; Python %s; PyYAML %s' % (cv, sys.version.split()[0], yaml.__version__)


def run_cbmc(args, log_path):
    try:
        p = subprocess.run([CBMC] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=CBMC_TIMEOUT_S)
        rc, out = p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        rc, out = 'timeout', (e.stdout or '') if isinstance(e.stdout, str) else ''
    except OSError as e:
        rc, out = 'error', str(e)
    with open(log_path, 'w') as f:
        f.write('$ %s %s\n' % (CBMC, ' '.join(args)))
        f.write(out)
        f.write('\n[exit code: %s]\n' % rc)
    return rc, out


def main(argv=None):
    import yaml
    ap = argparse.ArgumentParser()
    ap.add_argument('--board-header', required=True)
    ap.add_argument('--sidecar', required=True)
    ap.add_argument('--signal', required=True)
    ap.add_argument('--gpio-macro', required=True)
    ap.add_argument('--read-macro', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--label', default='')
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)

    prop_path = os.path.join(HERE, 'property.c')
    gen_path = os.path.join(HERE, 'gen_harness.py')
    hashes = [('board header', a.board_header), ('sidecar', a.sidecar), ('property', prop_path),
              ('generator', gen_path), ('gate/driver', os.path.abspath(__file__))]
    rep = ['A-02 polarity check (a02check.py)']
    if a.label:
        rep.append('run: %s' % a.label)
    rep.append('check: %s against the stated polarity of %s' % (a.read_macro, a.signal))
    rep.append('inputs (sha256):')
    for name, p in hashes:
        rep.append('  %-12s %s  %s' % (name, sha256_file(p), os.path.basename(p)))
    rep.append('tools: %s' % tool_versions())

    with open(a.board_header) as f:
        header = f.read()
    try:
        with open(a.sidecar) as f:
            sc = yaml.load(f, Loader=yaml.SafeLoader)
    except yaml.YAMLError as e:
        sc = None
        rep.append('sidecar YAML error: %s' % e)
    ext = extract(header, a.gpio_macro, a.read_macro)
    g = fact_gate(sc, a.signal, ext)
    rep.append('sidecar status: %s' % (g.status if g.status else 'not stated'))

    def finish(verdict, lines):
        rep.append('')
        rep.append('VERDICT: %s' % verdict)
        rep.extend(lines)
        text = '\n'.join(rep) + '\n'
        with open(os.path.join(a.out, 'report.txt'), 'w') as f:
            f.write(text)
        sys.stdout.write(text)
        return {'PROVEN': 0, 'VIOLATED': 1}.get(verdict, 2)

    if g.reasons:
        return finish('UNKNOWN', ['  reason: %s' % r for r in g.reasons] +
                      ['  no verification pass ran (only cbmc --version): the fact gate stops before CBMC.'])

    gen = _load_generator()
    meta = {'board header sha256': sha256_file(a.board_header), 'sidecar sha256': sha256_file(a.sidecar),
            'property sha256': sha256_file(prop_path), 'generator sha256': sha256_file(gen_path),
            'fault level': '%d (active_level %s)' % (g.fault_level, g.active_level),
            'pin': g.pin, 'GPIO definition line': ext.gpio_line, 'read macro line': ext.read_line}
    with open(prop_path) as f:
        prop = f.read()
    try:
        harness = gen.generate(ext.gpio_define, ext.read_define, a.read_macro, g.tokens, g.port_index,
                               g.pin_index, g.fault_level, prop, meta)
    except gen.GenerationError as e:
        return finish('UNKNOWN', ['  reason: harness generation failed: %s' % e])
    hpath = os.path.join(a.out, 'harness.c')
    with open(hpath, 'w') as f:
        f.write(harness)
    rep.append('generated harness (sha256): %s  harness.c' % sha256_file(hpath))

    rc_p, out_p = run_cbmc([hpath] + CBMC_PROPERTY_FLAGS, os.path.join(a.out, 'cbmc-property.log'))
    rc_c, out_c = run_cbmc([hpath] + CBMC_COVER_FLAGS, os.path.join(a.out, 'cbmc-cover.log'))
    rep.append('cbmc property pass: cbmc harness.c %s  (exit %s)' % (' '.join(CBMC_PROPERTY_FLAGS), rc_p))
    rep.append('cbmc reachability pass: cbmc harness.c %s  (exit %s)' % (' '.join(CBMC_COVER_FLAGS), rc_c))
    extra = {}
    for pid in failing_without_trace(out_p):
        # Owner rule: every failing property gets its own trace; rerun CBMC for that property alone.
        args = [hpath] + CBMC_PROPERTY_FLAGS + ['--property', pid]
        rc_x, out_x = run_cbmc(args, os.path.join(a.out, 'cbmc-property-%s.log' % pid))
        rep.append('cbmc per-property pass: cbmc harness.c %s  (exit %s)' % (' '.join(args[1:]), rc_x))
        extra[pid] = out_x
    d = decide(rc_p, out_p, rc_c, out_c, extra)
    if d.verdict == 'UNKNOWN':
        return finish('UNKNOWN', ['  reason: %s' % d.reason, '  logs: cbmc-property.log, cbmc-cover.log'])

    fault = g.fault_meaning if g.fault_meaning else 'fault (meaning not stated in the sidecar)'
    level_txt = '%s = %d' % (g.active_level, g.fault_level)
    lines = ['  scope: source; the value of %s only' % a.read_macro,
             '  property A02-P1a: if %s is at the stated fault level (%s), %s reports a fault (non-zero)'
             % (g.pin, level_txt, a.read_macro),
             '                    (catches missed faults)',
             '  property A02-P1b: if %s reports a fault (non-zero), %s is at the stated fault level (%s)'
             % (a.read_macro, g.pin, level_txt),
             '                    (catches false alarms)',
             '  the fault level means: %s' % fault,
             'checked facts:']
    lines += ['  - %s' % c for c in g.checked_facts]
    lines += ['  - %s defined once, unconditionally, line %d: %s' % (a.gpio_macro, ext.gpio_line, ext.gpio_define),
              '  - %s defined once, unconditionally, line %d: %s' % (a.read_macro, ext.read_line, ext.read_define),
              ('  - CBMC property pass (--unwinding-assertions): all %d properties SUCCESS' % d.n_props
               if d.verdict == 'PROVEN' else
               '  - CBMC property pass (--unwinding-assertions): %s FAILURE; the other %d properties SUCCESS'
               % (' and '.join(d.failed), d.n_props - len(d.failed))),
              '  - CBMC reachability pass: %s' % ('2 of 2 cover goals satisfied (pin low, pin high)'
                                                  if d.verdict == 'PROVEN' else
                                                  '%d cover goals reported (see cbmc-cover.log)' % d.n_cover),
              'assumptions:']
    lines += ['  - (model) %s' % s for s in MODEL_ASSUMPTIONS]
    lines += ['  - (sidecar) %s' % s for s in g.sidecar_assumptions]
    if d.verdict == 'VIOLATED':
        lines.append('counterexamples (one trace per failing property; full traces in the CBMC logs):')
        for tag in d.failed:
            t = d.traces[tag]
            lvl = _num(t['a02_pin_level'])
            reported = _num(t['a02_macro_value']) != 0
            lines += ['  %s FAILURE (trace from the %s):' % (tag, d.trace_source[tag]),
                      '    %s level = %s (%s), px4_arch_gpioread returned %s, %s = %s (%s)'
                      % (g.pin, lvl, 'fault level' if lvl == g.fault_level else 'not the fault level',
                         _num(t['a02_read_value']), a.read_macro, _num(t['a02_macro_value']),
                         'fault reported' if reported else 'no fault reported'),
                      '    raw: %s' % ', '.join('%s=%s' % (k, t[k]) for k in TRACE_VARS if k in t)]
    return finish(d.verdict, lines)


def _num(s):
    return int(s.rstrip('uU'))


if __name__ == '__main__':
    sys.exit(main())
