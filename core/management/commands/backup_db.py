"""Keep one consistent copy of the SQLite database per day.

Copying db.sqlite3 with cp can catch it mid-write; SQLite's own backup API
cannot. These copies sit on the same disk as the shop, so they undo a mistake
or a corrupted file, not a lost server — that needs Lightsail snapshots too.

To restore: stop `web` and `jobs`, copy the chosen file over the live database,
start them again.
"""
import os
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone


class Command(BaseCommand):
    help = "Save today's copy of the database, unless it already exists."

    def add_arguments(self, parser):
        parser.add_argument('--dir', type=Path, help='Default: backups/ beside the database.')
        parser.add_argument('--keep', type=int, default=14, help='Copies to keep (default: 14).')

    def handle(self, *args, **options):
        if connection.vendor != 'sqlite':
            raise CommandError('Only SQLite is backed up here; use your Postgres host for this.')
        if options['keep'] < 1:
            raise CommandError('--keep must be at least 1.')

        folder = options['dir'] or Path(settings.DATABASES['default']['NAME']).parent / 'backups'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = folder / f'db-{timezone.localdate():%Y-%m-%d}.sqlite3'
        if target.exists():
            return

        # Written under another name first, so a half-finished copy is never
        # mistaken for today's backup.
        partial = target.with_suffix('.partial')
        partial.unlink(missing_ok=True)
        partial.touch(mode=0o600)  # Customer names, phones and addresses.
        connection.ensure_connection()
        copy = sqlite3.connect(partial)
        try:
            connection.connection.backup(copy)
            result = copy.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            copy.close()
        if result != 'ok':
            raise CommandError(f'The copy failed its integrity check: {result}')
        os.replace(partial, target)

        for old in sorted(folder.glob('db-*.sqlite3'))[:-options['keep']]:
            old.unlink()
        self.stdout.write(f'Saved {target}')
