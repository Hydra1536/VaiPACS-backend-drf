import random
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_auth.utils import getPasswordErrors
from app_ris.enums import OrderStatusEnum, PriorityEnum, SexEnum
from app_ris.models import Order, Patient
from app_ris.utils import createOrder
from utils_common.seed_utils import assertSeedAllowed

# Synthetic demo data only: every name, MRN and indication below is made up.
SEED = 20261130
STAFF_PASSWORD = "Vaipacs@123"
# (email, first name, last name, role)
STAFF = [
    ("admin@g.com", "Nusrat", "Jahan", "Admin"),
    ("desk@g.com", "Farhana", "Akter", "Front desk"),
    ("tech@g.com", "Tanvir", "Hasan", "Technologist"),
    ("rad@g.com", "Sabrina", "Chowdhury", "Radiologist"),
    ("rad1@g.com", "Imran", "Kabir", "Radiologist"),
]
PATIENT_COUNT = 40
ORDER_COUNT = 36
TODAY_ORDER_COUNT = 6
REPEAT_PATIENT_COUNT = 6  # patients with a second order
DAYS_BACK = 10

MALE_FIRST_NAMES = [
    "Abul", "Badrul", "Delwar", "Golam", "Jashim", "Kamrul", "Mostafa", "Nurul",
    "Rafiq", "Selim", "Tofazzal", "Shafiq", "Monir", "Arif", "Sohel", "Faruk",
]  # fmt: skip
FEMALE_FIRST_NAMES = [
    "Shirin", "Nasima", "Rehana", "Salma", "Shahnaz", "Parveen", "Fahmida",
    "Laila", "Sharmin", "Rumana", "Jesmin", "Nargis", "Anjuman", "Dilruba",
    "Ferdousi",
]  # fmt: skip
LAST_NAMES = [
    "Rahman", "Hossain", "Islam", "Ahmed", "Akter", "Begum", "Khatun", "Uddin",
    "Miah", "Sarkar", "Talukder", "Bhuiyan", "Chowdhury", "Siddique", "Mollah",
    "Sheikh", "Khan", "Haque", "Alam", "Karim", "Paul", "Das", "Saha", "Roy",
    "Barua",
]  # fmt: skip
INDICATIONS = [
    "Sudden right-sided weakness and expressive aphasia; last known well 07:40",
    "Two episodes of transient left arm numbness, r/o TIA",
    "Thunderclap headache, CT negative; r/o SAH / venous sinus thrombosis",
    "Vertigo, ataxia and diplopia; r/o posterior circulation infarct",
    "Follow-up of left MCA infarct, day 5",
    "Known AF off anticoagulation, new dysarthria",
    "Woke up with left facial droop and slurred speech; wake-up stroke protocol",
    "Acute right homonymous hemianopia since this morning",
    "Post-thrombolysis day 1 review; assess infarct extent and haemorrhage",
    "Sudden confusion and word-finding difficulty in a hypertensive diabetic",
    "Recurrent amaurosis fugax, right eye; carotid stenosis on Doppler",
    "Left leg weakness for 6 hours; CT shows no bleed",
    "Sudden onset ataxic gait and vomiting; r/o cerebellar infarct",
    "Transient global aphasia lasting 30 minutes, now resolved",
    "Follow-up of right PCA infarct, week 2",
    "Young patient with neck pain and Horner syndrome; r/o carotid dissection",
    "Fluctuating left hemiparesis; r/o capsular warning syndrome",
    "Sudden dizziness and dysphagia; r/o lateral medullary infarct",
    "Seizure followed by right arm weakness; Todd's paresis vs stroke",
    "Known small vessel disease, new gait decline and falls",
]
REFERRING_PHYSICIANS = [
    "Dr. Mahfuza Rahman (Neurology)",
    "Dr. Ashraful Kabir (Neurology)",
    "Dr. Tahmina Sultana (Emergency)",
    "Dr. Rezwan Haque (Emergency)",
    "Dr. Shamima Nasrin Alam (Medicine)",
    "Dr. Kazi Ehsanul Bari (Medicine)",
    "Dr. Nafisa Chowdhury (Neurology)",
    "Dr. Mahmudul Hasan Talukder (Emergency)",
]
CANCEL_REASONS = [
    "Non-MRI-conditional pacemaker; switched to CT",
    "Patient declined: claustrophobia",
    "Duplicate request",
]


def getAgeBirthDate(rng, today, age):
    """A birth date that makes the patient exactly `age` years old today."""
    last_birthday = date(today.year - age, today.month, min(today.day, 28))
    return last_birthday - timedelta(days=rng.randint(1, 360))


def getDemoMrns(rng):
    """The demo patients' MRNs: the first draw from random.Random(SEED)."""
    return [str(mrn) for mrn in rng.sample(range(2000000, 3000000), PATIENT_COUNT)]


def getStaffPassword(password):
    """The demo staff password: --password, else STAFF_PASSWORD in dev, else
    DEMO_SEED_PASSWORD (required with APP_DEBUG off, never the dev default), checked
    by the project's password rules. Never printed or logged."""
    if settings.DEBUG:
        password = password or STAFF_PASSWORD
    else:
        password = password or settings.DEMO_SEED_PASSWORD
        if not password:
            raise CommandError(
                "With APP_DEBUG off the demo staff password is required: set "
                "DEMO_SEED_PASSWORD or pass --password."
            )
        if password == STAFF_PASSWORD:
            raise CommandError(
                "The dev default demo password is not allowed with APP_DEBUG off."
            )
    if password != STAFF_PASSWORD:
        errors = getPasswordErrors(password, None)
        if errors:
            raise CommandError("Demo staff password rejected: " + " ".join(errors))
    return password


class Command(BaseCommand):
    help = (
        "Demo data (APP_DEBUG=True or ALLOW_DEMO_SEED=true): clinical roles, 5 staff logins, "
        "synthetic patients and orders. Idempotent; never deletes anything. "
        "--with-studies then runs seed_demo_studies (synthetic MRI images)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--with-studies",
            action="store_true",
            help="Also run seed_demo_studies (slow: builds and processes images).",
        )
        parser.add_argument(
            "--slices", type=int, default=12, help="Passed to seed_demo_studies."
        )
        parser.add_argument(
            "--no-reading", action="store_true", help="Passed to seed_demo_studies."
        )
        parser.add_argument(
            "--password",
            help="Staff password (APP_DEBUG off: else DEMO_SEED_PASSWORD; required).",
        )
        parser.add_argument(
            "--reset-passwords",
            action="store_true",
            help="APP_DEBUG off: also set the password of staff that already exist.",
        )

    def handle(self, *args, **options):
        self.seedBase(options["password"], options["reset_passwords"])
        # after the base seed commits: images are written per study, not in one transaction
        if options["with_studies"]:
            call_command(
                "seed_demo_studies",
                slices=options["slices"],
                no_reading=options["no_reading"],
                stdout=self.stdout,
            )
        self.assignReaders()

    def assignReaders(self):
        """Reading physicians on some open orders, once (the worklist's "Assigned to
        me"): rad@g.com and rad1@g.com take turns on the ready-to-read orders and on
        every fourth scheduled or exam-begun one. Skipped when any demo order already
        has a reader (an assignment changed in the UI stays)."""
        orders = Order.objects.filter(
            patient__mrn__in=getDemoMrns(random.Random(SEED))
        ).order_by("accession_number")
        if orders.filter(assigned_to__isnull=False).exists():
            return
        readers = list(User.objects.filter(email__in=["rad@g.com", "rad1@g.com"]))
        if len(readers) < 2:
            return
        open_orders = orders.filter(
            status__in=[
                OrderStatusEnum.SCHEDULED.value,
                OrderStatusEnum.IMAGES_UPLOADING.value,
            ]
        )
        picked = list(orders.filter(status=OrderStatusEnum.READY_FOR_READ.value))
        picked += list(open_orders)[::4]
        for index, order in enumerate(picked):
            Order.objects.filter(pk=order.pk).update(
                assigned_to=readers[index % 2], version=order.version + 1
            )
        self.stdout.write(f"Assigned reading physicians to {len(picked)} orders.")

    @transaction.atomic
    def seedBase(self, password, reset_passwords):
        assertSeedAllowed("seed_demo")
        # dev keeps the old behaviour (every run sets the password); with APP_DEBUG
        # off an existing account keeps its password unless --reset-passwords
        reset_passwords = reset_passwords or settings.DEBUG
        staff_count = User.objects.filter(email__in=[s[0] for s in STAFF]).count()
        if reset_passwords or staff_count < len(STAFF):
            password = getStaffPassword(password)
        else:
            password = None
        call_command("seed_clinical_roles", stdout=self.stdout)
        staff = self.seedStaff(password, reset_passwords)

        rng = random.Random(SEED)
        mrns = getDemoMrns(rng)
        desk_user = staff["desk@g.com"]
        existing = Patient.objects.filter(mrn__in=mrns)
        # synthetic data must never land on a real record that happens to share an MRN
        if existing.exclude(created_by=desk_user).exists():
            raise CommandError(
                "A demo MRN belongs to a patient the demo seed did not create: "
                "refusing to seed. Nothing was changed."
            )
        if existing.exists():
            self.stdout.write("Demo patients already exist: skipped patients/orders.")
        else:
            patients = self.seedPatients(rng, mrns, desk_user)
            orders = self.seedOrders(rng, patients, desk_user)
            self.stdout.write(
                f"Created {len(patients)} patients and {len(orders)} orders "
                f"({len(CANCEL_REASONS)} cancelled)."
            )

        if password == STAFF_PASSWORD:  # the dev default only (refused with DEBUG off)
            heading = "Demo logins (password Vaipacs@123):"
        elif password:
            heading = "Demo logins (the password you set; not shown):"
        else:
            heading = "Demo logins (passwords unchanged):"
        self.stdout.write(self.style.SUCCESS(heading))
        for email, _, _, role in STAFF:
            self.stdout.write(f"  {email:<12} {role}")

    def seedStaff(self, password, reset_passwords):
        users = {}
        for email, first_name, last_name, role_name in STAFF:
            user = User.objects.filter(email=email).first()
            if user is None:
                user = User(
                    email=email,
                    username=email,
                    first_name=first_name,
                    last_name=last_name,
                    user_type=UserTypeEnum.ADMIN.value,
                    email_verified_at=timezone.now(),
                    is_active=True,
                )
            if user.pk is None or reset_passwords:
                user.set_password(password)
            user.save()
            user.groups.add(Group.objects.get(name=role_name))
            users[email] = user
        return users

    def seedPatients(self, rng, mrns, created_by):
        today = timezone.localdate()
        patients = []
        for index, mrn in enumerate(mrns):
            if index == 17:
                sex = SexEnum.OTHER.value
            else:
                sex = rng.choice([SexEnum.MALE.value, SexEnum.FEMALE.value])
            first_names = {
                SexEnum.MALE.value: MALE_FIRST_NAMES,
                SexEnum.FEMALE.value: FEMALE_FIRST_NAMES,
            }.get(sex, MALE_FIRST_NAMES + FEMALE_FIRST_NAMES)
            # stroke population: skewed older; exactly one patient is 90+
            age = 91 if index == 5 else min(int(rng.triangular(22, 89, 74)), 88)
            patients.append(
                Patient(
                    mrn=mrn,
                    first_name=rng.choice(first_names),
                    last_name=rng.choice(LAST_NAMES),
                    birth_date=getAgeBirthDate(rng, today, age),
                    sex=sex,
                    created_by=created_by,
                )
            )
        Patient.objects.bulk_create(patients)
        # spread registration times over the same window as the orders
        now = timezone.now()
        for patient in patients:
            registered = now - timedelta(
                days=DAYS_BACK + 1, minutes=rng.randint(0, 999)
            )
            Patient.objects.filter(pk=patient.pk).update(
                created_at=registered, updated_at=registered
            )
        return patients

    def getOrderTimes(self, rng):
        """ORDER_COUNT aware datetimes: several today, the rest over DAYS_BACK days."""
        now = timezone.localtime()
        today_start = timezone.make_aware(datetime.combine(now.date(), time.min))
        minutes_today = max(int((now - today_start).total_seconds() // 60) - 1, 1)
        # rng.random() always uses the same amount of the random stream; randint(1, minutes_today)
        # would not (it depends on the time of day), which made every later draw, and so which patient
        # gets which study, differ between runs (updated 2026-12-05)
        times = [
            now - timedelta(minutes=1 + int(rng.random() * minutes_today))
            for _ in range(TODAY_ORDER_COUNT)
        ]
        for _ in range(ORDER_COUNT - TODAY_ORDER_COUNT):
            day = now.date() - timedelta(days=rng.randint(1, DAYS_BACK))
            clock = time(hour=rng.randint(7, 21), minute=rng.randint(0, 59))
            times.append(timezone.make_aware(datetime.combine(day, clock)))
        return sorted(times)

    def getPriority(self, rng):
        roll = rng.random()
        if roll < 0.15:
            return PriorityEnum.STAT.value
        if roll < 0.45:
            return PriorityEnum.URGENT.value
        return PriorityEnum.ROUTINE.value

    def seedOrders(self, rng, patients, created_by):
        first_order_patients = rng.sample(patients, ORDER_COUNT - REPEAT_PATIENT_COUNT)
        order_patients = first_order_patients + rng.sample(
            first_order_patients, REPEAT_PATIENT_COUNT
        )
        rng.shuffle(order_patients)

        orders = []
        # sorted times: accession numbers rise with order time within a day
        for patient, created_at in zip(order_patients, self.getOrderTimes(rng)):
            order = createOrder(
                patient=patient,
                priority=self.getPriority(rng),
                clinical_indication=rng.choice(INDICATIONS),
                referring_physician=rng.choice(REFERRING_PHYSICIANS),
                created_by=created_by,
                on_date=timezone.localdate(created_at),
            )
            Order.objects.filter(pk=order.pk).update(
                created_at=created_at, updated_at=created_at
            )
            orders.append(order)

        older_orders = orders[: ORDER_COUNT - TODAY_ORDER_COUNT]
        for order, reason in zip(
            rng.sample(older_orders, len(CANCEL_REASONS)), CANCEL_REASONS
        ):
            Order.objects.filter(pk=order.pk).update(
                status=OrderStatusEnum.CANCELLED.value,
                cancel_reason=reason,
                version=order.version + 1,
            )
        return orders
