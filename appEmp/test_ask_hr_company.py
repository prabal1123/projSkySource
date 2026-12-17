"""Ask HR: company-wide questions."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.utils import timezone

from app_organizations.entitlements import grant_modules
from app_organizations.models import OrganizationMember
from app_organizations.modules import MODULES
from appEmp.ask_hr import COMPANY_KEYS, OWNER_ONLY, PROMPTS, _more_chips, answer, match_keys, viewer_for
from appEmp.models import Attendance, EmployeeExitRequest, empProfile
from appEmp.test_payroll_service import PayrollBase


class AskHrCompanyTests(PayrollBase):
    def setUp(self):
        super().setUp()
        for org in (self.org1, self.org2):
            grant_modules(org, list(MODULES))
        self.a = self.make(self.org1, "co_a@example.com")
        self.other = self.make(self.org2, "co_other@example.com")
        self.name(self.a, "Insider")
        self.name(self.other, "Outsider")
        self.owner = get_user_model().objects.create_user(
            username="co_owner@example.com", email="co_owner@example.com", password="x")
        empProfile.objects.filter(user=self.owner).delete()
        OrganizationMember.objects.update_or_create(
            user=self.owner, defaults={"organization": self.org1, "role": "owner"})

    def name(self, emp, first):
        get_user_model().objects.filter(pk=emp.user_id).update(first_name=first, last_name="")

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def ask(self, key):
        return answer(self.fresh(self.owner), key)

    def test_every_button_matches_only_its_own_question(self):
        for key, (label, _) in PROMPTS.items():
            self.assertEqual(match_keys(label), [key], label)

    def test_typed_questions(self):
        cases = {
            "who is absent today": "today_attendance",
            "total salary this month": "payroll_total",
            "how much did we pay": "payroll_total",
            "how many employees do we have": "headcount",
            "how is my attendance": "month_attendance",
            "where is my salary slip": "payslip",
        }
        for text, key in cases.items():
            self.assertEqual(match_keys(text), [key], text)

    def test_employee_is_refused_every_company_question(self):
        for key in COMPANY_KEYS:
            self.assertIn("only for", answer(self.a.user, key), key)

    def test_owner_can_ask_every_company_question(self):
        for key in COMPANY_KEYS:
            text = self.ask(key)
            self.assertNotIn("only for", text, key)
            self.assertNotIn("not enabled", text, key)

    def test_hr_permission_does_not_give_owner_questions(self):
        self.a.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="appEmp",
            codename__in=["view_hr_dashboard", "manage_employees", "manage_salary"]))
        user = self.fresh(self.a.user)
        self.assertIn("Attendance for", answer(user, "today_attendance"))
        for key in OWNER_ONLY:
            self.assertEqual(answer(user, key), "This is only for the owner.", key)

    def test_owner_buttons_listed_and_employee_has_none(self):
        owner_chips = _more_chips(viewer_for(self.fresh(self.owner)))
        self.assertIn(PROMPTS["payroll_total"][0], owner_chips)
        self.assertNotIn(PROMPTS["payroll_total"][0], _more_chips(self.a))

    def test_answers_stay_inside_the_organization(self):
        today = timezone.localdate()
        for emp in (self.a, self.other):
            Attendance.objects.create(employee=emp, date=today, status="ABSENT")
            EmployeeExitRequest.objects.create(
                employee=emp, exit_type="RESIGNATION", reason="Test",
                proposed_last_working_date=today)
            empProfile.objects.filter(pk=emp.pk).update(date_hired=today)
        for key in ("today_attendance", "resignations", "new_joiners"):
            text = self.ask(key)
            self.assertIn("Insider", text, key)
            self.assertNotIn("Outsider", text, key)
