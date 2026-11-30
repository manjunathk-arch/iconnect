# models.py — HybbConnect

from django.db import models
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from django.contrib.auth.models import AbstractUser
from django.contrib.auth import get_user_model


# ---------------------------------------------------------
# 1️⃣ LOCATION MODEL
# ---------------------------------------------------------
class Location(models.Model):
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=100)

    def __str__(self):
        return f"{self.code} - {self.name}"


def validate_grooming_photo(image):
    """Validate size and decoded image format before accepting an audit photo."""
    from PIL import Image, UnidentifiedImageError
    from django.core.exceptions import ValidationError

    if image.size > 5 * 1024 * 1024:
        raise ValidationError("Employee photo must be 5 MB or smaller.")
    allowed = {"JPEG": {"jpg", "jpeg"}, "PNG": {"png"}, "WEBP": {"webp"}}
    ext = (image.name.rsplit(".", 1)[-1].lower() if "." in image.name else "")
    try:
        image.seek(0)
        with Image.open(image) as decoded:
            if decoded.width * decoded.height > 25_000_000:
                raise ValidationError("Employee photo dimensions are too large.")
            decoded.verify()
            fmt = decoded.format
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError("Upload a valid JPEG, PNG, or WebP image.")
    finally:
        image.seek(0)
    if fmt not in allowed or ext not in allowed[fmt]:
        raise ValidationError("Photo extension and image format must match (JPEG, PNG, or WebP).")


class GroomingAudit(models.Model):
    PASS = "pass"
    FAIL = "fail"
    RESULT_CHOICES = [(PASS, "Pass"), (FAIL, "Fail")]

    kitchen_location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="grooming_audits")
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="grooming_audits")
    auditor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="conducted_grooming_audits")
    audit_datetime = models.DateTimeField(default=timezone.now, editable=False)
    jewelry_accessories = models.CharField(max_length=4, choices=RESULT_CHOICES)
    shoes = models.CharField(max_length=4, choices=RESULT_CHOICES)
    hands_nails = models.CharField(max_length=4, choices=RESULT_CHOICES)
    hair_net = models.CharField(max_length=4, choices=RESULT_CHOICES)
    overall_result = models.CharField(max_length=4, choices=RESULT_CHOICES, editable=False)
    employee_photo = models.ImageField(upload_to="grooming_audits/%Y/%m/", validators=[validate_grooming_photo])
    remarks = models.TextField(blank=True)
    employee_name_snapshot = models.CharField(max_length=301)
    employee_id_snapshot = models.CharField(max_length=20)
    designation_snapshot = models.CharField(max_length=30)
    location_name_snapshot = models.CharField(max_length=120)
    auditor_name_snapshot = models.CharField(max_length=301)
    auditor_role_snapshot = models.CharField(max_length=30)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-audit_datetime", "-id"]
        indexes = [
            models.Index(fields=["kitchen_location", "-audit_datetime"], name="groom_loc_date_idx"),
            models.Index(fields=["employee", "-audit_datetime"], name="groom_emp_date_idx"),
            models.Index(fields=["auditor", "-audit_datetime"], name="groom_aud_date_idx"),
            models.Index(fields=["audit_datetime"], name="groom_date_idx"),
            models.Index(fields=["overall_result", "-audit_datetime"], name="groom_result_date_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Grooming audit records are immutable.")
        results = [self.jewelry_accessories, self.shoes, self.hands_nails, self.hair_net]
        if any(value not in {self.PASS, self.FAIL} for value in results):
            raise ValidationError("All four grooming checks must be completed.")
        self.overall_result = self.PASS if all(value == self.PASS for value in results) else self.FAIL
        if self.employee_id and not self.employee_name_snapshot:
            self.employee_name_snapshot = self.employee.get_full_name() or self.employee.username
        if self.employee_id and not self.employee_id_snapshot:
            self.employee_id_snapshot = self.employee.employee_id
        if self.employee_id and not self.designation_snapshot:
            self.designation_snapshot = self.employee.role
        if self.kitchen_location_id and not self.location_name_snapshot:
            self.location_name_snapshot = str(self.kitchen_location)
        if self.auditor_id and not self.auditor_name_snapshot:
            self.auditor_name_snapshot = self.auditor.get_full_name() or self.auditor.username
        if self.auditor_id and not self.auditor_role_snapshot:
            self.auditor_role_snapshot = self.auditor.role
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.employee_id_snapshot} - {self.audit_datetime:%Y-%m-%d %H:%M} ({self.overall_result})"


# ---------------------------------------------------------
# 2️⃣ CORRECT CUSTOM USER MODEL  (ONLY ONE)
# ---------------------------------------------------------
class CustomUser(AbstractUser):
    employee_id = models.CharField(max_length=20, unique=True)
    role = models.CharField(
        max_length=20,
        choices=[
            ('kitchen_staff', 'Kitchen Staff'),
            ('kitchen_manager', 'Kitchen Manager'),
            ('cluster_manager', 'Cluster Manager'),
            ('owner', 'Owner'),
            ('admin', 'Admin'),
        ]
    )
    location = models.ForeignKey('Location', on_delete=models.SET_NULL, null=True, blank=True)

    # Django's createsuperuser command prompts for fields listed here.  Both
    # fields are required by this model, so including them prevents it from
    # trying to save empty values (which violates the unique employee_id
    # constraint once another empty value already exists).
    REQUIRED_FIELDS = ["email", "employee_id", "role"]

    class Meta:
        indexes = [
            models.Index(fields=["role", "is_active"], name="user_role_active_idx"),
            models.Index(fields=["role", "location"], name="user_role_location_idx"),
        ]

    def __str__(self):
        return self.username or self.email or self.employee_id


# ---------------------------------------------------------
# 3️⃣ TICKET MODEL
# ---------------------------------------------------------
class Ticket(models.Model):
    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Assigned', 'Assigned'),
        ('Reassigned', 'Reassigned'),
        ('In Progress', 'In Progress'),
        ('Resolved', 'Resolved'),
        ('Closed', 'Closed'),
        ('Rejected', 'Rejected'),
    ]

    ticket_number = models.CharField(max_length=20, unique=True, blank=True, null=True)
    employee = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="tickets")
    employee_code = models.CharField(max_length=20, blank=True, null=True)
    name = models.CharField(max_length=100, blank=True, null=True)

    location = models.ForeignKey("Location", on_delete=models.SET_NULL, null=True, blank=True)

    concern = models.CharField(max_length=200)
    concern_category = models.CharField(max_length=200, blank=True, null=True)
    description = models.TextField()
    closing_remarks = models.TextField(null=True, blank=True)
    owner_closer_remarks = models.TextField(blank=True, null=True)
    cluster_closer_remarks = models.TextField(blank=True, null=True)

    


    assigned_owner = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="tickets_owned"
    )

    reassigned_to = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tickets_reassigned'
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="Pending")
    mobile_number = models.CharField(max_length=15, blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    staff_confirmed = models.BooleanField(default=False)
    staff_confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["status", "-created_at"], name="ticket_status_created_idx"),
            models.Index(fields=["location", "-created_at"], name="ticket_location_created_idx"),
            models.Index(fields=["assigned_owner", "-created_at"], name="ticket_owner_created_idx"),
            models.Index(fields=["reassigned_to", "-created_at"], name="ticket_reassign_created_idx"),
            models.Index(fields=["employee", "-created_at"], name="ticket_employee_created_idx"),
        ]


    def __str__(self):
        return f"Ticket #{self.ticket_number}"

    # ⭐ AUTO-GENERATE TICKET NUMBER HERE
    def save(self, *args, **kwargs):
        if not self.ticket_number:
            last = Ticket.objects.order_by('-id').first()

            if last and last.ticket_number and last.ticket_number.startswith("TIK-"):
                last_num = int(last.ticket_number.split("-")[1])
                new_num = last_num + 1
            else:
                new_num = 1

            self.ticket_number = f"TIK-{new_num:05d}"

        super().save(*args, **kwargs)




# ---------------------------------------------------------
# 4️⃣ STAFF PERFORMANCE
# ---------------------------------------------------------
class StaffPerformance(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    month = models.CharField(max_length=20)
    bau_status = models.CharField(max_length=50)

    rating = models.DecimalField(max_digits=4, decimal_places=2)
    incentive = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    ot_sacoff_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    referral_bonus = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    dsat_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    wrong_order_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    mrd_deduction_staff = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    other_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    earning_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    deduction_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    def __str__(self):
        return f"{self.employee.username} - {self.month}"


# ---------------------------------------------------------
# 5️⃣ KITCHEN LOG
# ---------------------------------------------------------
class KitchenLog(models.Model):
    CATEGORY_CHOICES = [
        ("Reporting Issue", "Reporting Issue"),
        ("Kot Process", "Kot Process"),
        ("Behaviour Issue", "Behaviour Issue"),
        ("Grooming", "Grooming"),
        ("Assigned Task Not Completed", "Assigned Task Not Completed"),
        
    ]

    staff = models.ForeignKey(
        "CustomUser",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="staff_logs",
        limit_choices_to={"role__in": ["kitchen_staff", "kitchen_manager"]},
    )

    emp_id = models.CharField(max_length=50, blank=True, null=True)
    emp_name = models.CharField(max_length=100, blank=True, null=True)
    location = models.CharField(max_length=50, default="UNKNOWN")

    category = models.CharField(max_length=200, choices=CATEGORY_CHOICES)
    remarks = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    log_date = models.DateField(default=timezone.now, verbose_name="Log Date")

    is_acknowledged = models.BooleanField(default=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["location", "-created_at"], name="klog_location_created_idx"),
            models.Index(fields=["log_date"], name="klog_date_idx"),
            models.Index(fields=["staff", "-created_at"], name="klog_staff_created_idx"),
            models.Index(fields=["is_acknowledged"], name="klog_ack_idx"),
        ]

    def __str__(self):
        if self.staff:
            return f"{self.staff.username} - {self.category}"
        return f"{self.emp_name or 'Unknown'} ({self.emp_id or 'N/A'}) - {self.category}"


# ---------------------------------------------------------
# 6️⃣ CLUSTER MANAGER PROFILE
# ---------------------------------------------------------
User = get_user_model()

class ClusterManagerProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="cluster_manager_profile")
    locations = models.ManyToManyField(Location, related_name="cluster_managers")

    def __str__(self):
        return self.user.username


# ---------------------------------------------------------
# 7️⃣ SALARY SLIP
# ---------------------------------------------------------
class SalarySlip(models.Model):
    employee = models.ForeignKey(User, on_delete=models.CASCADE, related_name='salary_slips')

    month = models.CharField(max_length=20)
    year = models.IntegerField()

    present_days = models.IntegerField(null=True, blank=True)
    lop_days = models.IntegerField(null=True, blank=True)

    sac_off_ot = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    rating_incentive = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    km_mrd_incentive = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    arrears = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    referral_bonus = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    mrd_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    km_mrd_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    photo_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    missing_item_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    net_pay = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.employee.username} - {self.month}-{self.year}"


# ---------------------------------------------------------
# 8️⃣ ORDER PHOTO
# ---------------------------------------------------------
class OrderPhoto(models.Model):
    order_id = models.CharField(max_length=50)
    photo = models.ImageField(upload_to="order_photos/", null=True, blank=True)

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True
    )

    uploaded_at = models.DateTimeField(default=timezone.now)

    location = models.ForeignKey("Location", on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["location", "-uploaded_at"], name="photo_location_uploaded_idx"),
            models.Index(fields=["uploaded_by", "-uploaded_at"], name="photo_user_uploaded_idx"),
        ]

    def __str__(self):
        return f"{self.order_id} - {self.uploaded_by.username if self.uploaded_by else 'Unknown'}"


class Notification(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE)
    sent_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sent_notifications",
    )
    notification_type = models.CharField(max_length=50, default="general")
    message = models.TextField()
    link = models.CharField(max_length=255, blank=True, null=True)
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=["user", "is_read", "-created_at"], name="notif_user_read_created_idx"),
            models.Index(fields=["notification_type", "-created_at"], name="notif_type_created_idx"),
        ]


class DailyStaffLogin(models.Model):
    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name="daily_logins",
        limit_choices_to={"role": "kitchen_staff"},
    )
    login_date = models.DateField(default=timezone.localdate)
    first_login_at = models.DateTimeField(default=timezone.now)
    last_login_at = models.DateTimeField(default=timezone.now)
    login_count = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("user", "login_date")
        ordering = ["-login_date", "user__username"]
        indexes = [
            models.Index(fields=["login_date"], name="daily_login_date_idx"),
            models.Index(fields=["user", "login_date"], name="daily_login_user_date_idx"),
        ]

    def __str__(self):
        return f"{self.user} - {self.login_date}"


class StaffRoster(models.Model):
    BREAK_SHIFT = "break_shift"
    STAIR_SHIFT = "stair_shift"
    WEEKLY_OFF = "weekly_off"

    SHIFT_TYPE_CHOICES = [
        (BREAK_SHIFT, "Break Shift"),
        (STAIR_SHIFT, "Stair Shift"),
        (WEEKLY_OFF, "Weekly Off"),
    ]

    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="roster_assignments",
        limit_choices_to={"role": "kitchen_staff"},
    )
    location = models.ForeignKey(
        "Location",
        on_delete=models.PROTECT,
        related_name="roster_assignments",
    )
    roster_date = models.DateField()
    shift_code = models.CharField(max_length=20)
    shift_type = models.CharField(max_length=20, choices=SHIFT_TYPE_CHOICES)
    login_time = models.TimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_rosters",
    )
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["roster_date", "staff__employee_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["staff", "roster_date"],
                name="unique_staff_roster_date",
            ),
            models.CheckConstraint(
                check=(
                    Q(shift_type="weekly_off", login_time__isnull=True)
                    | (~Q(shift_type="weekly_off") & Q(login_time__isnull=False))
                ),
                name="roster_login_time_matches_shift",
            ),
        ]
        indexes = [
            models.Index(fields=["location", "roster_date"], name="roster_location_date_idx"),
            models.Index(fields=["staff", "roster_date"], name="roster_staff_date_idx"),
            models.Index(fields=["is_published", "roster_date"], name="roster_pub_date_idx"),
        ]

    def clean(self):
        super().clean()

        if self.staff_id:
            inactive_record = EmployeeInactiveRecord.objects.filter(
                employee=self.staff, status__in=["Scheduled", "Inactive"],
                last_working_day__lt=self.roster_date,
            ).filter(Q(reactivation_effective_date__isnull=True) | Q(reactivation_effective_date__gt=self.roster_date)).exists()
            if inactive_record:
                raise ValidationError({"staff": "Roster assignments cannot be made after the employee's last working day."})
            if self.staff.role != "kitchen_staff":
                raise ValidationError({"staff": "Roster can be assigned only to kitchen staff."})

            future_transfer = StaffMovement.objects.filter(employee=self.staff, to_location=self.location, effective_date__lte=self.roster_date, status__in=["ACCEPTED", "SCHEDULED", "COMPLETED"]).exists()
            historical_assignment = EmployeeLocationHistory.objects.filter(employee=self.staff, location=self.location, valid_from__lte=self.roster_date).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=self.roster_date)).exists()
            if self.staff.location_id != self.location_id and not (future_transfer or historical_assignment):
                raise ValidationError(
                    {"location": "Roster location must match the staff member's assignment on the roster date."}
                )

        if self.shift_type == self.WEEKLY_OFF:
            if self.login_time:
                raise ValidationError({"login_time": "Weekly Off must not have a login time."})
            self.shift_code = "WO"
        else:
            if not self.login_time:
                raise ValidationError({"login_time": "Working shifts require a login time."})
            if not self.shift_code:
                raise ValidationError({"shift_code": "Working shifts require a shift code."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def publish(self):
        self.is_published = True
        self.published_at = timezone.now()
        self.save(update_fields=["is_published", "published_at", "updated_at"])

    def __str__(self):
        return f"{self.staff} - {self.roster_date} - {self.shift_code}"



# models.py
class StaffTimeUpdate(models.Model):
    TYPE_CHOICES = (
        ("TO", "Time Off (TO)"),
        ("SAC_OFF", "SAC Off"),
    )

    staff = models.ForeignKey(User, on_delete=models.CASCADE, related_name="time_updates")
    update_type = models.CharField(max_length=20, choices=TYPE_CHOICES)

    # TO fields
    ot_hours = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    ot_date = models.DateField(null=True, blank=True)

    # SAC OFF fields
    sac_off_date = models.DateField(null=True, blank=True)

    remarks = models.TextField()

    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="updated_time_entries")
    updated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["staff", "-updated_at"], name="stime_staff_updated_idx"),
            models.Index(fields=["updated_by", "-updated_at"], name="stime_by_updated_idx"),
        ]

    def __str__(self):
        return f"{self.staff} - {self.update_type}"



# models.py
from django.utils import timezone
from datetime import timedelta

class Attendance(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="attendance_records"
    )
    date = models.DateField(default=timezone.localdate)
    punch_in = models.DateTimeField(null=True, blank=True)
    punch_out = models.DateTimeField(null=True, blank=True)

    working_hours = models.DurationField(null=True, blank=True)

    class Meta:
        unique_together = ("user", "date")
        ordering = ["-date"]
        indexes = [
            models.Index(fields=["user", "date"], name="attendance_user_date_idx"),
            models.Index(fields=["date"], name="attendance_date_idx"),
        ]

    def save(self, *args, **kwargs):
        if self._state.adding and EmployeeInactiveRecord.objects.filter(employee=self.user, status__in=["Scheduled", "Inactive"], last_working_day__lt=self.date).filter(Q(reactivation_effective_date__isnull=True) | Q(reactivation_effective_date__gt=self.date)).exists():
            raise ValidationError("Attendance cannot be added after the employee's last working day.")
        if self.punch_in and self.punch_out:
            self.working_hours = self.punch_out - self.punch_in
        super().save(*args, **kwargs)


class DailyAttendance(models.Model):
    TYPES = [(v, v) for v in ("Present", "LOP", "Weekly OFF", "LOP I", "LOP U", "Half Day")]
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="daily_attendance")
    attendance_date = models.DateField()
    attendance_type = models.CharField(max_length=20, choices=TYPES)
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="daily_attendance")
    marked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="marked_daily_attendance")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["employee", "attendance_date"], name="unique_daily_attendance_employee_date")]
        indexes = [models.Index(fields=["attendance_date", "location"], name="daily_att_date_loc_idx")]

    def save(self, *args, **kwargs):
        if self._state.adding and EmployeeInactiveRecord.objects.filter(employee=self.employee, status__in=["Scheduled", "Inactive"], last_working_day__lt=self.attendance_date).filter(Q(reactivation_effective_date__isnull=True) | Q(reactivation_effective_date__gt=self.attendance_date)).exists():
            raise ValidationError("Attendance cannot be added after the employee's last working day.")
        super().save(*args, **kwargs)


class AttendanceAuditLog(models.Model):
    attendance = models.ForeignKey(DailyAttendance, on_delete=models.PROTECT, related_name="audit_logs")
    old_attendance_type = models.CharField(max_length=20, blank=True)
    new_attendance_type = models.CharField(max_length=20)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    changed_at = models.DateTimeField(auto_now_add=True)
    correction_reason = models.TextField(blank=True)
    action_type = models.CharField(max_length=20, default="create")


class StaffMovement(models.Model):
    STATUS = [(x, x.replace("_", " ").title()) for x in ("PENDING_ACCEPTANCE", "ACCEPTED", "REJECTED", "SCHEDULED", "COMPLETED", "CANCELLED")]
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="staff_movements")
    from_location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="movements_from")
    to_location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="movements_to")
    effective_date = models.DateField()
    movement_reason = models.CharField(max_length=100)
    remarks = models.TextField(blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="requested_movements")
    requested_at = models.DateTimeField(auto_now_add=True)
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="accepted_movements")
    accepted_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="rejected_movements")
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    status = models.CharField(max_length=24, choices=STATUS, default="PENDING_ACCEPTANCE")
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "effective_date"], name="movement_status_date_idx"), models.Index(fields=["employee", "effective_date"], name="movement_employee_date_idx")]

    def save(self, *args, **kwargs):
        if self._state.adding and EmployeeInactiveRecord.objects.filter(employee=self.employee, status__in=["Scheduled", "Inactive"], last_working_day__lte=self.effective_date).filter(Q(reactivation_effective_date__isnull=True) | Q(reactivation_effective_date__gt=self.effective_date)).exists():
            raise ValidationError({"employee": "An inactive request is effective on or before this movement date."})
        super().save(*args, **kwargs)


class EmployeeLocationHistory(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="location_history")
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    valid_from = models.DateField()
    valid_to = models.DateField(null=True, blank=True)
    movement_reference = models.ForeignKey(StaffMovement, on_delete=models.PROTECT, null=True, blank=True, related_name="location_history")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["employee", "valid_from"]
        indexes = [models.Index(fields=["employee", "valid_from", "valid_to"], name="emp_loc_hist_dates_idx")]


class StaffMovementAuditLog(models.Model):
    movement = models.ForeignKey(StaffMovement, on_delete=models.PROTECT, related_name="audit_logs")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=30)
    reason = models.TextField(blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)


class EmployeeInactiveRecord(models.Model):
    REASONS = [(x, x) for x in ("Abscond", "Long Leave", "Ask to leave", "Better offer")]
    SCHEDULED = "Scheduled"
    INACTIVE = "Inactive"
    CANCELLED = "Cancelled"
    REACTIVATED = "Reactivated"
    STATUSES = [(x, x) for x in (SCHEDULED, INACTIVE, CANCELLED, REACTIVATED)]

    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="inactive_history")
    employee_code_snapshot = models.CharField(max_length=20)
    employee_name_snapshot = models.CharField(max_length=301)
    designation_snapshot = models.CharField(max_length=30)
    location_snapshot = models.CharField(max_length=120)
    manager_reason = models.CharField(max_length=20, choices=REASONS)
    created_at = models.DateTimeField(auto_now_add=True)
    last_working_day = models.DateField()
    reactivation_effective_date = models.DateField(null=True, blank=True)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="initiated_inactive_requests")
    remarks = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=SCHEDULED)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="updated_inactive_records")

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["employee"], condition=Q(status__in=["Scheduled", "Inactive"]), name="unique_open_inactive_record")]
        indexes = [models.Index(fields=["status", "last_working_day"], name="inactive_status_day_idx"), models.Index(fields=["employee", "-created_at"], name="inactive_employee_date_idx")]


class EmployeeInactiveAuditLog(models.Model):
    record = models.ForeignKey(EmployeeInactiveRecord, on_delete=models.PROTECT, related_name="audit_logs")
    action = models.CharField(max_length=30)
    old_values = models.JSONField(default=dict, blank=True)
    new_values = models.JSONField(default=dict, blank=True)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    correction_reason = models.TextField(blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)



# ---------------------------------------------------------
# 6️⃣ QUALITY FEEDBACK
# ---------------------------------------------------------
class QualityFeedback(models.Model):
    CATEGORY_CHOICES = [
        ("KOT Marking", "KOT Marking"),
        ("Follow SOP", "Follow SOP"),
        ("Quality Check", "Quality Check"),
        ("Correct Portioning", "Correct Portioning"),
        ("Order Verification before packing", "Order Verification before packing"),
        ("Use Dossier", "Use Dossier"),
        ("Follow dispatch checklist", "Follow dispatch checklist"),
        ("Photo Adherence", "Photo Adherence"),
        ("Productivity", "Productivity"),
        ("Call Cust or Thank u notes", "Call Cust or Thank u notes"),
        ("traning Coruse Not Completed - Salary Hold", "traning Coruse Not Completed - Salary Hold"),
    ]

    staff = models.ForeignKey(
        "CustomUser",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="quality_feedbacks",
        limit_choices_to={"role": "kitchen_staff"},
    )

    raised_by = models.ForeignKey(
        "CustomUser",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="raised_quality_feedback",
    )

    emp_id = models.CharField(max_length=50, blank=True, null=True)
    emp_name = models.CharField(max_length=100, blank=True, null=True)
    location = models.CharField(max_length=50, default="UNKNOWN")

    category = models.CharField(max_length=100, choices=CATEGORY_CHOICES)
    remarks = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    feedback_date = models.DateField(default=timezone.now, verbose_name="Feedback Date")

    is_acknowledged = models.BooleanField(default=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["staff", "-created_at"], name="qfb_staff_created_idx"),
            models.Index(fields=["raised_by", "-created_at"], name="qfb_raised_created_idx"),
            models.Index(fields=["location", "feedback_date"], name="qfb_location_date_idx"),
            models.Index(fields=["is_acknowledged"], name="qfb_ack_idx"),
        ]

    def __str__(self):
        if self.staff:
            return f"{self.staff.username} - {self.category}"
        return f"{self.emp_name or 'Unknown'} ({self.emp_id or 'N/A'}) - {self.category}"
