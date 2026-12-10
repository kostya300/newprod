from django.db import models
import uuid
from django.contrib.auth.models import AbstractUser
from django.utils.translation import gettext_lazy as _
# Create your models here.

# users/models.py
from django.db import models
import uuid
from django.contrib.auth.models import AbstractUser
from django.utils.translation import gettext_lazy as _

# ... ваши импорты и EmailVerificationToken ...

class User(AbstractUser):
    phone = models.CharField(_("Телефон"), max_length=15, blank=True)
    avatar = models.ImageField(_("Аватар"), upload_to="avatars/", blank=True, null=True)
    bonus_points = models.PositiveIntegerField(_("Бонусные баллы"), default=0)
    discount = models.DecimalField(_("Скидка (%)"), max_digits=3, decimal_places=1, default=0.0)
    is_verified = models.BooleanField(_('Email подтверждён'), default=False)
    is_2fa_enabled = models.BooleanField(_('2FA включена'), default=False)

    class Meta:
        db_table = "user"
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"
    def unread_notifications_count(self):
        return self.notifications.filter(is_read=False).count()

    def has_unread_notifications(self):
        return self.notifications.filter(is_read=False).exists()

    def __str__(self):
        return self.username
class TwoFACode(models.Model):
    """Временный 2FA код для верификации после логина."""
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    code = models.CharField(max_length=4)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "two_fa_code"

    def is_expired(self):
        from django.utils import timezone
        return timezone.now() >= self.expires_at

    def __str__(self):
        return f"2FA for {self.user.username} - {self.code}"


class EmailVerificationToken(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    token = models.UUIDField(default=uuid.uuid4, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self):
        return f"Верификация для {self.user.email}-{self.token}"