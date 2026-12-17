"""Ask HR: data isolation, role checks, leave rules and prompt matching."""
from datetime import date

from django.urls import reverse
from django.utils import timezone

from app_organizations.entitlements import grant_modules
from appEmp.ask_hr import PROMPTS, answer, match_keys
from appEmp.forms import LeaveRequestForm
from appEmp.models import LeaveBalance, LeaveRequest, LeaveTypeMaster, empProfile
from appEmp.test_payroll_service import PayrollBase


class AskHrTests(PayrollBase):
    def setUp(self):
        super().setUp()
        for org in (self.org1, self.org2):
            grant_modules(org, ["leave", "attendance", "holidays", "payroll"])
        self.boss = self.make(self.org1, "ask_boss@example.com")
        self.a = self.make(self.org1, "ask_a@example.com")
        self.b = self.make(self.org1, "ask_b@example.com")
        self.other = self.make(self.org2, "ask_other@example.com")
        empProfile.objects.filter(pk=self.a.pk).update(manager=self.boss)
        self.kind = LeaveTypeMaster.objects.create(
            organization=self.org1, name="Casual Leave", code="ASKCL")
        self.other_kind = LeaveTypeMaster.objects.create(
            organization=self.org2, name="Other Leave", code="ASKOL")
        self.day = date(timezone.localdate().year + 1, 3, 1)

    def balance(self, emp, days, year=None):
        return LeaveBalance.objects.create(
            employee=emp, leave_type=self.kind,
            year=year or timezone.localdate().year, total_allotted=days)

    def request_for(self, emp, kind=None, first=1, last=2):
        return LeaveRequest.objects.create(
            employee=emp, leave_type=kind or self.kind, reason="Test",
            start_date=self.day.replace(day=first), end_date=self.day.replace(day=last))

    def cancel(self, user, leave):
        self.client.force_login(user)
        return self.client.post(reverse("askHrCancelLeave"), {"id": str(leave.uuid)})

    def test_balance_is_only_your_own(self):
        self.balance(self.a, 10)
        self.balance(self.b, 3)
        text = answer(self.a.user, "leave_balance")
        self.assertIn("10 days", text)
        self.assertNotIn("3 days", text)

    def test_leave_status_is_only_your_own(self):
        self.request_for(self.b)
        self.assertEqual(answer(self.a.user, "leave_status"), "You have no leave requests yet.")

    def test_cannot_cancel_someone_elses_leave(self):
        leave = self.request_for(self.b)
        self.assertEqual(self.cancel(self.a.user, leave).status_code, 200)
        leave.refresh_from_db()
        self.assertEqual(leave.status, "PENDING")

    def test_can_cancel_own_leave(self):
        leave = self.request_for(self.a)
        self.cancel(self.a.user, leave)
        leave.refresh_from_db()
        self.assertEqual(leave.status, "CANCELLED")

    def test_employee_cannot_see_team(self):
        self.request_for(self.b)
        self.assertEqual(
            answer(self.b.user, "team_pending"), "This is only for managers and HR.")

    def test_manager_sees_only_own_team(self):
        self.request_for(self.a, first=1, last=2)
        self.request_for(self.b, first=10, last=11)
        self.request_for(self.other, kind=self.other_kind, first=20, last=21)
        text = answer(self.boss.user, "team_pending")
        self.assertEqual(len(text.splitlines()), 1)
        self.assertIn("01 Mar", text)

    def test_pending_requests_count_against_balance(self):
        self.balance(self.a, 3, year=self.day.year)
        self.request_for(self.a)
        form = LeaveRequestForm({
            "leave_type": self.kind.pk, "duration_type": "FULL_DAY", "reason": "Test",
            "start_date": self.day.replace(day=10), "end_date": self.day.replace(day=11),
        }, employee=self.a)
        self.assertFalse(form.is_valid())
        self.assertIn("Insufficient leave balance", str(form.errors))

    def test_each_prompt_matches_itself(self):
        for key, (label, _) in PROMPTS.items():
            self.assertEqual(match_keys(label), [key], label)
