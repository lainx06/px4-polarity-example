#!/usr/bin/env python3
"""Unit tests for the A-02 extraction, fact gate and verdict mapping.

Synthetic inputs only. No CBMC is run by these tests.
Run: python3 -I test_a02check.py   (from any directory; the module is loaded by path)
"""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


A = _load('a02check')
G = _load('gen_harness')

BOARD = """#pragma once
#if !defined(TRACE_PINS)
#define SOMETHING_ELSE 1
#endif
#define GPIO_VDD_5V_HIPOWER_nOC         /* PF13 */ (GPIO_INPUT |GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)
#define BOARD_ADC_HIPOWER_5V_OC (!px4_arch_gpioread(GPIO_VDD_5V_HIPOWER_nOC))
"""

SPEC = dict(signal='VDD_5V_HIPOWER_nOC', gpio_macro='GPIO_VDD_5V_HIPOWER_nOC',
            read_macro='BOARD_ADC_HIPOWER_5V_OC')


SRC = 'TEST: DS-010 p.17'


def sidecar(level='low', pin='PF13', signal='VDD_5V_HIPOWER_nOC', drop=(), **extra):
    entry = {'pin': pin, 'active_level': level, 'active_level_source': SRC,
             'external_pull': 'up', 'external_pull_source': SRC}
    entry.update(extra)
    for k in drop:
        entry.pop(k, None)
    return {'schema': 'a02-sidecar/0', 'signals': {signal: entry}}


def gate(board=BOARD, sc=None, spec=SPEC):
    sc = sidecar() if sc is None else sc
    ext = A.extract(board, spec['gpio_macro'], spec['read_macro'])
    return A.fact_gate(sc, spec['signal'], ext)


class FactGate(unittest.TestCase):
    def test_missing_active_level_exact_reason(self):
        g = gate(sc=sidecar(drop=('active_level',)))
        self.assertEqual(g.reasons,
                         ['missing hardware fact: electrical polarity of VDD_5V_HIPOWER_nOC (PF13)'])

    def test_low_and_high_pass(self):
        self.assertEqual(gate(sc=sidecar('low')).reasons, [])
        self.assertEqual(gate(sc=sidecar('low')).fault_level, 0)
        self.assertEqual(gate(sc=sidecar('high')).fault_level, 1)

    def test_invalid_levels_unknown(self):
        for bad in ('Low', 'active-low', '0', 0, True, None, ''):
            g = gate(sc=sidecar(bad))
            self.assertEqual(len(g.reasons), 1, bad)
            if bad is None:
                self.assertIn('missing hardware fact', g.reasons[0])
            else:
                self.assertIn('invalid hardware fact', g.reasons[0])

    def test_missing_signal_entry(self):
        g = gate(sc={'schema': 'a02-sidecar/0', 'signals': {}})
        self.assertEqual(g.reasons, ['missing hardware fact: sidecar entry for VDD_5V_HIPOWER_nOC'])

    def test_missing_pin(self):
        g = gate(sc=sidecar(drop=('pin',)))
        self.assertTrue(any('pin of VDD_5V_HIPOWER_nOC' in r for r in g.reasons), g.reasons)

    def test_names_are_opaque_keys(self):
        """Renaming the signal and both macros (no '_n', no 'OC') changes nothing in the gate result."""
        renamed = BOARD.replace('GPIO_VDD_5V_HIPOWER_nOC', 'GPIO_SIG_A').replace(
            'BOARD_ADC_HIPOWER_5V_OC', 'MACRO_B')
        spec = dict(signal='SIG_A', gpio_macro='GPIO_SIG_A', read_macro='MACRO_B')
        for lvl in ('low', 'high'):
            a = gate(sc=sidecar(lvl))
            b = gate(board=renamed, sc=sidecar(lvl, signal='SIG_A'), spec=spec)
            self.assertEqual((a.reasons, a.fault_level), (b.reasons, b.fault_level))
        a = gate(sc=sidecar(drop=('active_level',)))
        b = gate(board=renamed, sc=sidecar(signal='SIG_A', drop=('active_level',)), spec=spec)
        self.assertEqual(b.reasons, ['missing hardware fact: electrical polarity of SIG_A (PF13)'])
        self.assertEqual(len(a.reasons), len(b.reasons))

    def test_gate_ignores_the_macro_body(self):
        """The gate result does not depend on the '!' in the read macro."""
        variant = BOARD.replace('(!px4_arch_gpioread', '(px4_arch_gpioread')
        for lvl in ('low', 'high'):
            a = gate(sc=sidecar(lvl))
            b = gate(board=variant, sc=sidecar(lvl))
            self.assertEqual((a.reasons, a.fault_level), (b.reasons, b.fault_level))


class SourcesAndPull(unittest.TestCase):
    """v3: active_level needs a non-empty source; an explicit, sourced external pull-up fact is required."""

    def test_unsourced_active_level(self):
        for bad in (None, '', '   ', 5, [], {}):
            sc = sidecar(active_level_source=bad) if bad is not None else sidecar(drop=('active_level_source',))
            g = gate(sc=sc)
            self.assertEqual(g.reasons, ['unsourced hardware fact: active_level of VDD_5V_HIPOWER_nOC (PF13) has no source'],
                             repr(bad))
            self.assertEqual(g.checked_facts, [])

    def test_missing_external_pull_up_fact(self):
        for drop in (('external_pull', 'external_pull_source'), ('external_pull',)):
            g = gate(sc=sidecar(drop=drop))
            self.assertEqual(g.reasons, ['missing hardware fact: external pull-up on VDD_5V_HIPOWER_nOC (PF13)'], drop)
            self.assertEqual(g.checked_facts, [])

    def test_external_pull_not_up(self):
        for bad in ('down', 'none', 'Up', True, 1):
            g = gate(sc=sidecar(external_pull=bad))
            self.assertEqual(len(g.reasons), 1, bad)
            self.assertIn('external_pull of VDD_5V_HIPOWER_nOC (PF13) is', g.reasons[0])
            self.assertEqual(g.checked_facts, [])

    def test_unsourced_external_pull(self):
        for bad in ('', '  ', None):
            sc = sidecar(external_pull_source=bad) if bad is not None else sidecar(drop=('external_pull_source',))
            g = gate(sc=sc)
            self.assertEqual(g.reasons, ['unsourced hardware fact: external_pull of VDD_5V_HIPOWER_nOC (PF13) has no source'],
                             repr(bad))

    def test_missing_level_does_not_also_ask_for_its_source(self):
        g = gate(sc=sidecar(drop=('active_level', 'active_level_source')))
        self.assertEqual(g.reasons, ['missing hardware fact: electrical polarity of VDD_5V_HIPOWER_nOC (PF13)'])

    def test_checked_facts_name_what_was_checked(self):
        g = gate(sc=sidecar())
        self.assertEqual(g.reasons, [])
        self.assertEqual(g.checked_facts, [
            'PF13 configured as GPIO_INPUT|GPIO_FLOAT (no internal pull); external pull-up stated in sidecar '
            '(source: TEST: DS-010 p.17)',
            'active_level low stated in sidecar (source: TEST: DS-010 p.17)'])

    def test_pulldown_reason_does_not_cite_a_document(self):
        board = BOARD.replace('GPIO_FLOAT', 'GPIO_PULLDOWN')
        g = gate(board=board)
        self.assertEqual(len(g.reasons), 1)
        self.assertNotIn('DS-010', g.reasons[0])


class PinConfig(unittest.TestCase):
    def cfg(self, expr, pin='PF13'):
        board = BOARD.replace('(GPIO_INPUT |GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)', expr)
        return gate(board=board, sc=sidecar(pin=pin))

    def test_float_input_passes_with_checked_fact(self):
        g = self.cfg('(GPIO_INPUT |GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)')
        self.assertEqual(g.reasons, [])
        self.assertIn('PF13 configured as GPIO_INPUT|GPIO_FLOAT (no internal pull); external pull-up stated in sidecar '
                      '(source: TEST: DS-010 p.17)', g.checked_facts)

    def test_pulldown_unknown(self):
        g = self.cfg('(GPIO_INPUT|GPIO_PULLDOWN|GPIO_PORTF|GPIO_PIN13)')
        self.assertEqual(len(g.reasons), 1)
        self.assertIn('GPIO_PULLDOWN (internal pull-down)', g.reasons[0])
        self.assertIn('conflicts with the external pull-up', g.reasons[0])
        self.assertEqual(g.checked_facts, [])

    def test_pulldown_with_float_still_unknown(self):
        g = self.cfg('(GPIO_INPUT|GPIO_FLOAT|GPIO_PULLDOWN|GPIO_PORTF|GPIO_PIN13)')
        self.assertTrue(any('GPIO_PULLDOWN' in r for r in g.reasons), g.reasons)

    def test_not_input_unknown(self):
        for mode in ('GPIO_OUTPUT', 'GPIO_ALT', 'GPIO_ANALOG'):
            g = self.cfg('(%s|GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)' % mode)
            self.assertTrue(any('not configured as an input' in r for r in g.reasons), (mode, g.reasons))

    def test_input_token_absent_unknown(self):
        g = self.cfg('(GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)')
        self.assertTrue(any('not configured as an input' in r for r in g.reasons), g.reasons)

    def test_pullup_not_in_checked_set(self):
        g = self.cfg('(GPIO_INPUT|GPIO_PULLUP|GPIO_PORTF|GPIO_PIN13)')
        self.assertEqual(len(g.reasons), 1)
        self.assertIn('GPIO_FLOAT', g.reasons[0])

    def test_unrecognised_token_unknown(self):
        g = self.cfg('(GPIO_INPUT|GPIO_FLOAT|GPIO_EXTI|GPIO_PORTF|GPIO_PIN13)')
        self.assertTrue(any('GPIO_EXTI' in r for r in g.reasons), g.reasons)

    def test_non_or_expression_unknown(self):
        for expr in ('(GPIO_INPUT|GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13) & ~GPIO_FLOAT',
                     '(GPIO_INPUT+GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)', 'MAKE_PIN(F,13)'):
            g = self.cfg(expr)
            self.assertTrue(g.reasons, expr)

    def test_pin_mismatch_unknown(self):
        g = self.cfg('(GPIO_INPUT|GPIO_FLOAT|GPIO_PORTF|GPIO_PIN12)')
        self.assertTrue(any('pin mismatch' in r for r in g.reasons), g.reasons)
        g = self.cfg('(GPIO_INPUT|GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)', pin='PE15')
        self.assertTrue(any('pin mismatch' in r for r in g.reasons), g.reasons)

    def test_bad_pin_string_unknown(self):
        g = self.cfg('(GPIO_INPUT|GPIO_FLOAT|GPIO_PORTF|GPIO_PIN13)', pin='F13')
        self.assertTrue(g.reasons)

    def test_pin_check_reported_with_missing_level(self):
        board = BOARD.replace('GPIO_FLOAT', 'GPIO_PULLDOWN')
        g = gate(board=board, sc=sidecar(drop=('active_level',)))
        self.assertEqual(len(g.reasons), 2, g.reasons)


class Extraction(unittest.TestCase):
    def test_verbatim_lines(self):
        e = A.extract(BOARD, SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertEqual(e.reasons, [])
        self.assertEqual(e.read_define,
                         '#define BOARD_ADC_HIPOWER_5V_OC (!px4_arch_gpioread(GPIO_VDD_5V_HIPOWER_nOC))')
        self.assertEqual(e.read_line, 6)
        self.assertEqual(e.gpio_line, 5)

    def test_conditional_definition_unknown(self):
        board = BOARD.replace('#define BOARD_ADC_HIPOWER_5V_OC',
                              '#ifdef X\n#define BOARD_ADC_HIPOWER_5V_OC') + '#endif\n'
        e = A.extract(board, SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertTrue(any('conditional' in r for r in e.reasons), e.reasons)

    def test_if_inside_comment_ignored(self):
        board = '/* #if not real\n */\n' + BOARD
        e = A.extract(board, SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertEqual(e.reasons, [])

    def test_duplicate_and_undef_unknown(self):
        e = A.extract(BOARD + '#define BOARD_ADC_HIPOWER_5V_OC 0\n', SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertTrue(any('2 definitions' in r for r in e.reasons), e.reasons)
        e = A.extract(BOARD + '#undef GPIO_VDD_5V_HIPOWER_nOC\n', SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertTrue(any('#undef' in r for r in e.reasons), e.reasons)

    def test_missing_definition_unknown(self):
        e = A.extract(BOARD.replace('BOARD_ADC_HIPOWER_5V_OC', 'OTHER'), SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertTrue(any('0 definitions' in r for r in e.reasons), e.reasons)

    def test_continuation_unknown(self):
        board = BOARD.replace('(!px4_arch_gpioread(GPIO_VDD_5V_HIPOWER_nOC))',
                              '\\\n (!px4_arch_gpioread(GPIO_VDD_5V_HIPOWER_nOC))')
        e = A.extract(board, SPEC['gpio_macro'], SPEC['read_macro'])
        self.assertTrue(any('continuation' in r for r in e.reasons), e.reasons)


RES_OK = """** Results:
h.c function px4_arch_gpioread
[px4_arch_gpioread.assertion.1] line 30 A02-M1: read only of the modelled pin: SUCCESS
h.c function main
[main.assertion.1] line 50 A02-M2: the macro reads the pin exactly once: SUCCESS
[main.assertion.2] line 51 A02-P1a: if the pin is at the stated fault level, the macro reports a fault: SUCCESS
[main.assertion.3] line 53 A02-P1b: if the macro reports a fault, the pin is at the stated fault level: SUCCESS

** 0 of 4 failed (1 iterations)
VERIFICATION SUCCESSFUL
"""
COVER_OK = """** coverage results:
[main.coverage.1] file h.c line 44 function main condition 'a02_pin_level == 0u': SATISFIED
[main.coverage.2] file h.c line 45 function main condition 'a02_pin_level == 1u': SATISFIED

** 2 of 2 covered (100.0%)
"""


def _trace(prop_id, level, read, macro, desc):
    return """
Trace for %s:

State 20 file h.c function main line 40 thread 0
----------------------------------------------------
  a02_idr=%s (00000000 00000000 00000000 00000000)

State 21 file h.c function main line 41 thread 0
----------------------------------------------------
  a02_pin_level=%su (00000000 00000000 00000000 00000000)

State 30 file h.c function px4_arch_gpioread line 33 thread 0
----------------------------------------------------
  a02_read_value=%su (00000000 00000000 00000000 00000000)

State 35 file h.c function main line 47 thread 0
----------------------------------------------------
  a02_macro_value=%s (00000000 00000000 00000000 00000000)

Violated property:
  file h.c function main line 51 thread 0
  %s
""" % (prop_id, '8192u' if level else '0u', level, read, macro, desc)


P1A_DESC = 'A02-P1a: if the pin is at the stated fault level, the macro reports a fault'
P1B_DESC = 'A02-P1b: if the macro reports a fault, the pin is at the stated fault level'


def _fail(a=True, b=True, traces=True):
    res = RES_OK
    n = 0
    if a:
        res = res.replace('reports a fault: SUCCESS', 'reports a fault: FAILURE'); n += 1
    if b:
        res = res.replace('stated fault level: SUCCESS', 'stated fault level: FAILURE'); n += 1
    res = res.replace('VERIFICATION SUCCESSFUL', 'VERIFICATION FAILED').replace('0 of 4 failed', '%d of 4 failed' % n)
    if traces:
        if a:
            res += _trace('main.assertion.2', 0, 0, 0, P1A_DESC)
        if b:
            res += _trace('main.assertion.3', 1, 1, 1, P1B_DESC)
    return res


class Verdict(unittest.TestCase):
    def test_proven_needs_success_and_full_cover(self):
        v = A.decide(0, RES_OK, 0, COVER_OK)
        self.assertEqual(v.verdict, 'PROVEN')
        self.assertEqual(v.n_props, 4)

    def test_cover_incomplete_is_unknown(self):
        cov = COVER_OK.replace("1u': SATISFIED", "1u': FAILED").replace('2 of 2', '1 of 2')
        self.assertEqual(A.decide(0, RES_OK, 0, cov).verdict, 'UNKNOWN')

    def test_each_cover_goal_checked(self):
        one_failed = COVER_OK.replace("1u': SATISFIED", "1u': FAILED")
        self.assertEqual(A.decide(0, RES_OK, 0, one_failed).verdict, 'UNKNOWN')
        one_goal = '\n'.join(l for l in COVER_OK.splitlines() if 'coverage.2' not in l)
        self.assertEqual(A.decide(0, RES_OK, 0, one_goal).verdict, 'UNKNOWN')

    def test_cbmc_error_exit_is_unknown(self):
        self.assertEqual(A.decide(6, RES_OK, 0, COVER_OK).verdict, 'UNKNOWN')
        self.assertEqual(A.decide(0, RES_OK, 6, COVER_OK).verdict, 'UNKNOWN')

    def test_success_text_without_p1a_or_p1b_is_unknown(self):
        for tag in ('A02-P1a', 'A02-P1b'):
            res = '\n'.join(l for l in RES_OK.splitlines() if tag not in l)
            self.assertEqual(A.decide(0, res, 0, COVER_OK).verdict, 'UNKNOWN', tag)

    def test_v1_single_property_is_unknown(self):
        res = '\n'.join(l for l in RES_OK.splitlines() if 'A02-P1' not in l) + \
            '\n[main.assertion.2] line 51 A02-P1: the macro reports a fault iff the pin is at the stated fault level: SUCCESS\n'
        self.assertEqual(A.decide(0, res, 0, COVER_OK).verdict, 'UNKNOWN')

    def test_unwinding_failure_is_unknown(self):
        res = RES_OK.replace('** 0 of 4', '[main.unwind.0] line 9 unwinding assertion loop 0: FAILURE\n** 1 of 5')
        self.assertEqual(A.decide(0, res, 0, COVER_OK).verdict, 'UNKNOWN')

    def test_violated_both_directions_each_with_its_own_trace(self):
        v = A.decide(10, _fail(), 0, COVER_OK)
        self.assertEqual(v.verdict, 'VIOLATED')
        self.assertEqual(v.failed, ['A02-P1a', 'A02-P1b'])
        self.assertEqual(v.traces['A02-P1a'], {'a02_idr': '0u', 'a02_pin_level': '0u', 'a02_read_value': '0u',
                                               'a02_macro_value': '0'})
        self.assertEqual(v.traces['A02-P1b'], {'a02_idr': '8192u', 'a02_pin_level': '1u', 'a02_read_value': '1u',
                                               'a02_macro_value': '1'})

    def test_violated_one_direction(self):
        for a, b, tag in ((True, False, 'A02-P1a'), (False, True, 'A02-P1b')):
            v = A.decide(10, _fail(a, b), 0, COVER_OK)
            self.assertEqual((v.verdict, v.failed, list(v.traces)), ('VIOLATED', [tag], [tag]))

    def test_exit_10_without_p1_failure_is_unknown(self):
        res = RES_OK.replace('VERIFICATION SUCCESSFUL', 'VERIFICATION FAILED')
        self.assertEqual(A.decide(10, res, 0, COVER_OK).verdict, 'UNKNOWN')

    def test_model_assertion_failure_is_unknown(self):
        res = _fail().replace('modelled pin: SUCCESS', 'modelled pin: FAILURE')
        self.assertEqual(A.decide(10, res, 0, COVER_OK).verdict, 'UNKNOWN')

    def test_missing_trace_is_unknown_and_listed(self):
        res = _fail(traces=False) + _trace('main.assertion.2', 0, 0, 0, P1A_DESC)
        self.assertEqual(A.failing_without_trace(res), ['main.assertion.3'])
        self.assertEqual(A.decide(10, res, 0, COVER_OK).verdict, 'UNKNOWN')

    def test_missing_trace_taken_from_a_per_property_run(self):
        res = _fail(traces=False) + _trace('main.assertion.2', 0, 0, 0, P1A_DESC)
        extra = {'main.assertion.3': _fail(a=False)}
        v = A.decide(10, res, 0, COVER_OK, extra)
        self.assertEqual(v.verdict, 'VIOLATED')
        self.assertEqual(v.traces['A02-P1b']['a02_pin_level'], '1u')

    def test_no_failing_property_needs_a_trace_when_all_present(self):
        self.assertEqual(A.failing_without_trace(_fail()), [])
        self.assertEqual(A.failing_without_trace(RES_OK), [])


class Generator(unittest.TestCase):
    def test_unknown_token_rejected(self):
        with self.assertRaises(G.GenerationError):
            G.token_defines(['GPIO_EXTI'])

    def test_token_values(self):
        d = dict(G.TOKENS)
        self.assertEqual(d['GPIO_PORTF'], '(5u << 4)')
        self.assertEqual(d['GPIO_PIN13'], '(13u << 0)')
        self.assertEqual(d['GPIO_PULLDOWN'], '(2u << 16)')

    def test_fault_level_must_be_bit(self):
        with self.assertRaises(G.GenerationError):
            G.generate('#define A 1', '#define B 1', 'B', ['GPIO_PORTF', 'GPIO_PIN13'], 5, 13, 2, 'x', {})


if __name__ == '__main__':
    unittest.main(verbosity=2)
