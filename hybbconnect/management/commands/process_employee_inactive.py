from django.core.management.base import BaseCommand

from hybbconnect.employee_inactive import process_due_inactive_records


class Command(BaseCommand):
    help = "Process scheduled employee inactive records whose last working day has arrived."

    def handle(self, *args, **options):
        count = process_due_inactive_records()
        self.stdout.write(self.style.SUCCESS(f"Processed {count} due employee inactive record(s)."))
