from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS

from ...services.export_data import build_directory_export_zip


class Command(BaseCommand):
    help = "Export the directory catalog to a ZIP archive."

    def add_arguments(self, parser):
        parser.add_argument(
            "-o",
            "--output",
            type=Path,
            help="Target ZIP file or existing directory.",
        )
        parser.add_argument(
            "--database",
            default=DEFAULT_DB_ALIAS,
            help="Database alias to use.",
        )

    def handle(self, *args, **options):
        archive_bytes, default_filename = build_directory_export_zip(
            database=options["database"]
        )
        output = options["output"]

        if output is None:
            output_path = Path.cwd() / default_filename
        elif output.is_dir() or (
            not output.exists() and output.suffix.lower() != ".zip"
        ):
            output_path = output / default_filename
        else:
            output_path = output

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(archive_bytes)
        self.stdout.write(str(output_path))
