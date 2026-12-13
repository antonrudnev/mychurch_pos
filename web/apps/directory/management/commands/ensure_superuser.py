import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create or verify the initial Django superuser."

    def required_environment_value(self, name):
        value = os.environ.get(name)
        if not value:
            raise CommandError(
                f"{name} must be set to create the initial superuser."
            )
        return value

    def handle(self, *args, **options):
        username = self.required_environment_value("DJANGO_SUPERUSER_USERNAME")
        email = self.required_environment_value("DJANGO_SUPERUSER_EMAIL")
        password = self.required_environment_value("DJANGO_SUPERUSER_PASSWORD")

        User = get_user_model()
        try:
            user = User.objects.get(**{User.USERNAME_FIELD: username})
        except User.DoesNotExist:
            User.objects.create_superuser(
                **{
                    User.USERNAME_FIELD: username,
                    "email": email,
                    "password": password,
                }
            )
            self.stdout.write(f"Created Django superuser {username!r}.")
        else:
            if not user.is_superuser:
                raise CommandError(
                    f"User {username!r} already exists but is not a superuser."
                )
            self.stdout.write(
                f"Django superuser {username!r} already exists; leaving it unchanged."
            )
