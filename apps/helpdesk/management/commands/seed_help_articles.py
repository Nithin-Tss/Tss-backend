"""Create the starter help articles (also done automatically after `migrate`). Existing articles are left untouched."""
from django.core.management.base import BaseCommand

from apps.helpdesk.seeding import seed


class Command(BaseCommand):
    help = "Create the starter help articles (existing articles are left untouched)."

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS(f"{seed()} help article(s) created."))
