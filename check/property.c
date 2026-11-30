/* A-02 frozen property, v2 (the v1 "iff" property A02-P1 split into its two directions).
 * A02-P1a: if the pin is at FAULT_LEVEL, the macro under test reports a fault (non-zero).
 *          Catches missed faults.
 * A02-P1b: if the macro reports a fault, the pin is at FAULT_LEVEL. Catches false alarms.
 *          FAULT_LEVEL is the level the sidecar states (active_level low -> 0, high -> 1).
 * A02-M2:  modelling check, the macro reads the pin exactly once.
 * The two cover goals are checked in a separate CBMC pass (--cover cover): both pin levels
 * must be reachable, so a PROVEN result is not vacuous.
 */
int main(void)
{
  a02_idr = nondet_uint32();
  a02_pin_level = (a02_idr >> A02_EXPECTED_PIN) & 1u;
  __CPROVER_cover(a02_pin_level == 0u);
  __CPROVER_cover(a02_pin_level == 1u);

  int a02_macro_value = (A02_READ_MACRO);
  int a02_reported_fault = (a02_macro_value != 0);
  int a02_at_fault_level = (a02_pin_level == FAULT_LEVEL);

  __CPROVER_assert(a02_read_calls == 1u, "A02-M2: the macro reads the pin exactly once");
  __CPROVER_assert(!a02_at_fault_level || a02_reported_fault,
                   "A02-P1a: if the pin is at the stated fault level, the macro reports a fault");
  __CPROVER_assert(!a02_reported_fault || a02_at_fault_level,
                   "A02-P1b: if the macro reports a fault, the pin is at the stated fault level");
  return 0;
}
