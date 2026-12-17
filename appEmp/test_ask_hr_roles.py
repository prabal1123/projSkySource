"""Ask HR: owner and HR roles."""
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from app_organizations.entitlements import grant_modules
from app_organizations.models import OrganizationMember
from app_organizations.modules import MODULES
from appEmp.ask_hr import _more_chips, answer, match_keys
from appEmp.models import LeaveRequest, LeaveTypeMaster, empProfile
from appEmp.test_payroll_service import PayrollBase

BCAS = "Whose BCAS pass is expiring?"


class AskHrRoleTests(PayrollBase):
    def setUp(self):
        super().setUp()
        for org in (self.org1, self.org2):
            grant_modules(org, list(MODULES))
        self.a = self.make(self.org1, "role_a@example.com")
        self.other = self.make(self.org2, "role_other@example.com")
        self.owner = get_user_model().objects.create_user(
            username="role_owner@example.com", email="role_owner@example.com", password="x")
        empProfile.objects.filter(user=self.owner).delete()
        OrganizationMember.objects.update_or_create(
            user=self.owner, defaults={"organization": self.org1, "role": "owner"})

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def pending(self, emp, code, day):
        kind = LeaveTypeMaster.objects.create(
            organization=emp.organization, name=code, code=code)
        LeaveRequest.objects.create(
            employee=emp, leave_type=kind, reason="Test",
            start_date=date(2099, 3, int(day)), end_date=date(2099, 3, int(day)))

    def test_owner_without_profile_sees_only_own_organization(self):
        self.pending(self.a, "ROLEA", "01")
        self.pending(self.other, "ROLEB", "02")
        text = answer(self.fresh(self.owner), "team_pending")
        self.assertIn("ROLEA", text)
        self.assertNotIn("ROLEB", text)

    def test_owner_without_profile_has_no_personal_answers(self):
        self.assertEqual(answer(self.fresh(self.owner), "leave_balance"),
                         "This question needs an employee profile.")

    def test_employee_cannot_ask_bcas_expiring(self):
        self.assertEqual(answer(self.a.user, "bcas_expiring"),
                         "This is only for HR and the owner.")
        self.assertNotIn(BCAS, _more_chips(self.a))

    def test_hr_permission_allows_bcas_expiring(self):
        self.a.user.user_permissions.add(Permission.objects.get(
            content_type__app_label="appEmp", codename="manage_employees"))
        self.assertEqual(answer(self.fresh(self.a.user), "bcas_expiring"),
                         "No BCAS passes expire in the next 30 days.")

    def test_bcas_keywords(self):
        self.assertEqual(match_keys(BCAS), ["bcas_expiring"])
        self.assertEqual(match_keys("when does my bcas pass expire"), ["my_bcas"])

    def test_bcas_list_shows_only_due_passes(self):
        from datetime import timedelta
        from django.utils import timezone
        from appEmp.models import Airport, BCASPass

        airport = Airport.objects.create(name="Test Airport", code="ZZT", state="Test")
        today = timezone.localdate()

        def holder(org, name, *days):
            emp = self.make(org, f"bcas_{name.lower()}@example.com")
            get_user_model().objects.filter(pk=emp.user_id).update(first_name=name, last_name="")
            for d in days:
                BCASPass.objects.create(
                    employee=emp, pass_type="AVSEC", airport=airport,
                    issue_date=today - timedelta(days=365),
                    expiry_date=today + timedelta(days=d))
            return emp

        holder(self.org1, "Expired", -1)
        holder(self.org1, "Soon", 30)
        holder(self.org1, "Later", 31)
        holder(self.org1, "Renewed", -5, 200)
        holder(self.org2, "Outsider", 5)
        gone = holder(self.org1, "Gone", 5)
        empProfile.objects.filter(pk=gone.pk).update(is_active=False)

        lines = answer(self.fresh(self.owner), "bcas_expiring").splitlines()
        self.assertEqual([x.split(":")[0] for x in lines], ["Expired", "Soon"])
        self.assertIn("(expired)", lines[0])
        self.assertNotIn("(expired)", lines[1])
