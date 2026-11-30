from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .employee_inactive import process_due_inactive_records
from .models import (ClusterManagerProfile, DailyAttendance, EmployeeInactiveAuditLog,
                     EmployeeInactiveRecord, Location, StaffRoster)

User = get_user_model()


class EmployeeInactiveTests(TestCase):
    def setUp(self):
        self.loc1 = Location.objects.create(code="L1", name="Kitchen One")
        self.loc2 = Location.objects.create(code="L2", name="Kitchen Two")
        self.km = User.objects.create_user(username="km", password="pw", employee_id="KM1", role="kitchen_manager", location=self.loc1)
        self.cm = User.objects.create_user(username="cm", password="pw", employee_id="CM1", role="cluster_manager")
        ClusterManagerProfile.objects.create(user=self.cm).locations.add(self.loc1)
        self.admin = User.objects.create_user(username="admin", password="pw", employee_id="A1", role="admin", is_staff=True)
        self.staff = User.objects.create_user(username="staff", password="pw", employee_id="00123", first_name="Alex", last_name="Cook", role="kitchen_staff", location=self.loc1)
        self.other = User.objects.create_user(username="other", password="pw", employee_id="S2", role="kitchen_manager", location=self.loc1)
        self.outside = User.objects.create_user(username="outside", password="pw", employee_id="S3", role="kitchen_staff", location=self.loc2)

    def submit(self, employee, day=None, reason="Abscond"):
        return self.client.post(reverse("employee_inactive"), {"employee": employee.pk, "last_working_day": (day or timezone.localdate()).isoformat(), "manager_reason": reason, "remarks": "checked"})

    def test_kitchen_manager_can_request_for_staff_and_manager_in_authorized_kitchen(self):
        self.client.force_login(self.km)
        self.assertEqual(self.client.get(reverse("employee_inactive")).status_code, 200)
        self.submit(self.staff, timezone.localdate() + timedelta(days=3))
        self.submit(self.other, timezone.localdate() + timedelta(days=4), "Better offer")
        self.assertEqual(EmployeeInactiveRecord.objects.count(), 2)
        self.assertEqual(EmployeeInactiveRecord.objects.first().status, "Scheduled")

    def test_cluster_manager_scope_and_invalid_reason_are_rejected(self):
        self.client.force_login(self.cm)
        self.submit(self.outside, timezone.localdate() + timedelta(days=2))
        self.assertEqual(EmployeeInactiveRecord.objects.count(), 0)
        self.submit(self.staff, timezone.localdate() + timedelta(days=2), "Not allowed")
        self.assertEqual(EmployeeInactiveRecord.objects.count(), 0)

    def test_today_request_inactivates_employee_and_audits_creation_and_processing(self):
        self.client.force_login(self.km)
        before = timezone.now()
        self.submit(self.staff, timezone.localdate(), "Long Leave")
        self.staff.refresh_from_db()
        record = EmployeeInactiveRecord.objects.get(employee=self.staff)
        self.assertFalse(self.staff.is_active)
        self.assertGreaterEqual(record.created_at, before)
        self.assertEqual(record.status, "Inactive")
        self.assertEqual(record.audit_logs.count(), 2)

    def test_scheduled_processing_preserves_attendance_and_roster_history(self):
        self.staff.is_active = False
        self.staff.save(update_fields=["is_active"])
        old_day = timezone.localdate() - timedelta(days=1)
        roster = StaffRoster(staff=self.staff, location=self.loc1, roster_date=old_day, shift_code="WO", shift_type="weekly_off", created_by=self.km)
        roster.save()
        DailyAttendance.objects.create(employee=self.staff, attendance_date=old_day, attendance_type="Present", location=self.loc1, marked_by=self.km)
        record = EmployeeInactiveRecord.objects.create(employee=self.staff, employee_code_snapshot=self.staff.employee_id, employee_name_snapshot="Alex Cook", designation_snapshot="Kitchen Staff", location_snapshot=self.loc1.name, manager_reason="Abscond", last_working_day=timezone.localdate() - timedelta(days=1), initiated_by=self.km, status="Scheduled")
        self.assertEqual(process_due_inactive_records(), 1)
        record.refresh_from_db()
        self.assertEqual(record.status, "Inactive")
        self.assertFalse(self.staff.is_active)
        self.assertEqual(DailyAttendance.objects.count(), 1)
        with self.assertRaises(ValidationError):
            DailyAttendance.objects.create(employee=self.staff, attendance_date=timezone.localdate(), attendance_type="Present", location=self.loc1, marked_by=self.km)
        with self.assertRaises(ValidationError):
            StaffRoster(staff=self.staff, location=self.loc1, roster_date=timezone.localdate() + timedelta(days=1), shift_code="WO", shift_type="weekly_off", created_by=self.km).save()

    def test_admin_filters_exports_corrects_and_reactivates_with_audit(self):
        self.client.force_login(self.km)
        self.submit(self.staff, timezone.localdate())
        record = EmployeeInactiveRecord.objects.get(employee=self.staff)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("admin_employee_inactive")).status_code, 200)
        response = self.client.get(reverse("admin_employee_inactive"), {"employee_code": "001", "export": "csv"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("EmployeeCode", response.content.decode("utf-8-sig"))
        response = self.client.get(reverse("admin_employee_inactive"), {"export": "xlsx"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"PK"))
        self.client.post(reverse("admin_employee_inactive"), {"record": record.pk, "action": "correct", "manager_reason": "Better offer", "last_working_day": timezone.localdate().isoformat(), "correction_reason": "HR verified"})
        self.client.post(reverse("admin_employee_inactive"), {"record": record.pk, "action": "reactivate", "reactivation_effective_date": timezone.localdate().isoformat(), "correction_reason": "Approved return"})
        self.staff.refresh_from_db(); record.refresh_from_db()
        self.assertTrue(self.staff.is_active)
        self.assertEqual(record.status, "Reactivated")
        self.assertEqual(EmployeeInactiveAuditLog.objects.filter(record=record).count(), 4)
