"""Ask HR: role buttons on the dashboard panel."""
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.urls import reverse

from app_organizations.entitlements import grant_modules
from app_organizations.models import OrganizationMember
from app_organizations.modules import MODULES
from appEmp.ask_hr import COMPANY_KEYS, _more_chips, _panel_items, viewer_for
from appEmp.models import empProfile
from appEmp.test_payroll_service import PayrollBase


class AskHrDashboardPanelTests(PayrollBase):
    def setUp(self):
        super().setUp()
        grant_modules(self.org1, list(MODULES))
        self.a = self.make(self.org1, "dp_a@example.com")
        self.owner = get_user_model().objects.create_user(
            username="dp_owner@example.com", email="dp_owner@example.com", password="x")
        empProfile.objects.filter(user=self.owner).delete()
        OrganizationMember.objects.update_or_create(
            user=self.owner, defaults={"organization": self.org1, "role": "owner"})

    def page(self, items):
        return render_to_string("includes/ask_hr.html", {"ask_hr_items": items, "org_modules": list(MODULES)})

    def test_owner_panel_lists_company_buttons(self):
        viewer = viewer_for(get_user_model().objects.get(pk=self.owner.pk))
        items = _panel_items(viewer)
        keys = {key for key, _ in items}
        self.assertTrue({"headcount", "payroll_total"} <= keys)
        self.assertTrue(keys <= COMPANY_KEYS)
        html = self.page(items)
        self.assertIn(reverse("askHr", args=["payroll_total"]), html)

    def test_employee_panel_has_no_company_buttons(self):
        items = _panel_items(self.a)
        self.assertEqual(items, [])
        html = self.page(items)
        self.assertNotIn(reverse("askHr", args=["payroll_total"]), html)
        self.assertNotIn(reverse("askHr", args=["headcount"]), html)

    def test_chat_chips_still_plain_labels(self):
        viewer = viewer_for(get_user_model().objects.get(pk=self.owner.pk))
        chips = _more_chips(viewer)
        self.assertTrue(chips)
        self.assertTrue(all(isinstance(chip, str) for chip in chips))
