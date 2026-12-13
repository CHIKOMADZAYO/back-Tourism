from django.core.management.base import BaseCommand

from marketplace.unsplash_service import fill_missing_experience_images, is_configured


class Command(BaseCommand):
    help = "Fill blank Experience.image_url values from Unsplash, matched by coastal hub + category."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would be updated without saving.")
        parser.add_argument("--limit", type=int, default=None, help="Only process this many experiences.")

    def handle(self, *args, **options):
        if not is_configured():
            self.stdout.write(
                self.style.WARNING(
                    "UNSPLASH_ACCESS_KEY is not set on the server; nothing to do. "
                    "Set it in the environment and re-run."
                )
            )
            return
        checked, updated = fill_missing_experience_images(
            limit=options["limit"],
            dry_run=options["dry_run"],
            log=self.stdout.write,
        )
        verb = "would update" if options["dry_run"] else "updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"Checked {checked} experience(s) with no image; {verb} {updated}."
            )
        )
