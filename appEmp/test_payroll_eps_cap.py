"""EPS and EDLI wage ceiling, and employees who are not pension members."""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase

from appEmp.ctc import solve_ctc_structure
from appEmp.ecr import ecr_line, split_for_ecr
from appEmp.statutory import get_rule
from appEmp.test_payroll_phase6_7 import fake_employee
from appEmp.test_payroll_service import MONTH, YEAR
from appEmp.test_payroll_statutory import StatutoryBase

D = Decimal
ON_DATE = date(YEAR, MONTH, 1)


def part(wages, key):
    return (wages * get_rule(key, ON_DATE)).quantize(D("0.01"), rounding=ROUND_HALF_UP)


class PayrollCapTests(StatutoryBase):
    def calc_full_wage(self, **fields):
        p = self.auto_employee()
        self.profile(p, pf_mode="AUTO", pf_on_full_wage=True, **fields)
        return self.calc(p)

    def total(self, wages):
        return part(wages, "EPF_EMPLOYER_EPS_RATE") + part(wages, "EPF_EMPLOYER_EPF_RATE")

    def test_full_wage_keeps_pension_and_edli_at_the_ceiling(self):
        r = self.calc_full_wage()
        ceiling = get_rule("EPF_WAGE_CEILING", ON_DATE)
        self.assertEqual(r.pf, D("7200.00"))
        self.assertEqual(r.employer_eps, part(ceiling, "EPF_EMPLOYER_EPS_RATE"))
        self.assertEqual(r.employer_edli, part(ceiling, "EDLI_RATE"))
        self.assertEqual(r.employer_eps + r.employer_epf, self.total(D("60000")))

    def test_non_member_gets_the_whole_share_in_epf(self):
        r = self.calc_full_wage(eps_member=False)
        self.assertEqual(r.employer_eps, D("0"))
        self.assertEqual(r.employer_epf, self.total(D("60000")))

    def test_below_the_ceiling_is_unchanged(self):
        p = self.auto_employee(basic="8000", hra="2000")
        r = self.calc(p)
        self.assertEqual(r.employer_eps, part(D("10000"), "EPF_EMPLOYER_EPS_RATE"))
        self.assertEqual(r.employer_epf, part(D("10000"), "EPF_EMPLOYER_EPF_RATE"))


class EcrCapTests(SimpleTestCase):
    def record(self, eps):
        return SimpleNamespace(
            employee=fake_employee(), pf_wage_base=D("40000"), gross_earned=D("60000"),
            pf=D("4800"), employer_eps=D(eps), employer_epf=D("4800") - D(eps),
            days_in_period=30, payable_days=D("30"),
        )

    def fields(self, eps):
        details = {"uan": "100200300400", "name": "Zz Test"}
        return ecr_line(self.record(eps), details, D("25000")).split("#~#")

    def test_pension_and_edli_wages_are_capped(self):
        fields = self.fields("2082.50")
        self.assertEqual(fields[3:6], ["40000", "25000", "25000"])
        self.assertEqual(fields[6:9], ["4800", "2083", "2717"])

    def test_non_member_has_no_pension_wages(self):
        fields = self.fields("0")
        self.assertEqual(fields[3:6], ["40000", "0", "25000"])
        self.assertEqual(fields[6:9], ["4800", "0", "4800"])

    def test_old_record_over_the_limit_is_left_out(self):
        included, left_out = split_for_ecr([self.record("3332")], D("2082.50"))
        self.assertEqual(included, [])
        self.assertIn("above the legal limit", left_out[0][1])


class CtcCapTests(StatutoryBase):
    def test_full_wage_ctc_adds_up_with_capped_edli(self):
        result = solve_ctc_structure(D("100000"), 50, 40, ON_DATE, pf_on_full_wage=True)
        wages = result["statutory_wages"]
        capped = min(wages, get_rule("EPF_WAGE_CEILING", ON_DATE))
        expected = sum(
            (part(wages, key) for key in
             ("EPF_EMPLOYER_EPS_RATE", "EPF_EMPLOYER_EPF_RATE", "EPF_ADMIN_RATE")),
            part(capped, "EDLI_RATE"),
        )
        self.assertEqual(result["employer_pf"], expected)
        self.assertLessEqual(abs(result["difference"]), D("1"))
