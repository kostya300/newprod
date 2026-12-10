from django_ratelimit.decorators import ratelimit
import requests
from django.core.mail import send_mail
from django.urls import reverse_lazy
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.auth.decorators import login_required
from django.utils.decorators import method_decorator
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views import View
from .forms import RegisterForm, LoginForm, ProfileEditForm, AvatarEditForm
from django.contrib.auth.views import LoginView
from django.views.generic import FormView
from django.contrib.auth import logout
import logging
import random
from datetime import timedelta
from .models import EmailVerificationToken, TwoFACode, User
from store.models import Order, Notification
from django.views import generic
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.contrib.sites.shortcuts import get_current_site
from django.template.loader import render_to_string
from django.urls import reverse
from .tasks import send_email_verification
from django.utils.translation import gettext_lazy as _
from django.utils import timezone

logger = logging.getLogger(__name__)


def get_email_from_yandex(backend, details, response, user=None, *args, **kwargs):
    if backend.name == 'yandex-oauth2':
        if not details.get('email') and user:
            emails = response.get('emails', [])
            if emails:
                details['email'] = emails[0]
    return {'details': details}


@method_decorator(ratelimit(key='ip', rate='3/m'), name='post')
@method_decorator(ratelimit(key='post:email', rate='5/m'), name='post')
class UserRegisterView(View):
    template_name = 'store/register.html'

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect('home')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        form = RegisterForm()
        return render(request, self.template_name, {'form': form})

    def post(self, request):
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save(commit=False)
            user.is_verified = False
            user.save()
            token_obj, created = EmailVerificationToken.objects.get_or_create(user=user)
            current_site = get_current_site(request)
            send_email_verification.delay(user.id, current_site.domain)
            messages.info(request, "Регистрация успешна! Проверьте почту.")
            return render(request, 'info/verification_sent.html', {'user': user})
        else:
            messages.error(request, "Пожалуйста, исправьте ошибки ниже.")
        return render(request, self.template_name, {'form': form})


@login_required
def notifications(request):
    notifications = request.user.notifications.all()
    request.user.notifications.filter(is_read=False).update(is_read=True)
    return render(request, 'store/notifications.html', {'notifications': notifications})


def verify_email(request, token):
    token_obj = get_object_or_404(EmailVerificationToken, token=token)
    user = token_obj.user
    if user.is_verified:
        messages.info(request, "Ваш аккаунт уже активирован")
    else:
        user.is_verified = True
        user.save()
        messages.success(request, "Email успешно подтверждён! Теперь можно войти.")
    token_obj.delete()
    return redirect('users:login')


@method_decorator(ratelimit(key='ip', rate='5/m'), name='post')
@method_decorator(ratelimit(key='post:username', rate='3/m'), name='post')
class UserLoginView(View):
    template_name = 'store/login.html'
    redirect_authenticated_user = True
    success_url = reverse_lazy('home')

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and self.redirect_authenticated_user:
            return redirect(self.success_url or 'home')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        form = LoginForm()
        return render(request, self.template_name, {'form': form})

    def post(self, request):
        form = LoginForm(data=request.POST)
        if form.is_valid():
            user = form.get_user()
            # Сохраняем ID пользователя в сессии для 2FA
            request.session['2fa_user_id'] = user.id
            request.session['2fa_timestamp'] = timezone.now().timestamp()

            # Если 2FA включена — перенаправляем на страницу верификации
            if user.is_2fa_enabled:
                # Генерируем 4-значный код
                code = f"{random.randint(1000, 9999)}"
                # Удаляем старые неистёкшие коды
                TwoFACode.objects.filter(
                    user=user,
                    expires_at__gt=timezone.now()
                ).delete()
                # Создаём новый код (истекает через 5 минут)
                TwoFACode.objects.create(
                    user=user,
                    code=code,
                    expires_at=timezone.now() + timedelta(minutes=5)
                )
                # Отправляем код на email
                send_mail(
                    subject='Код подтверждения — ВИКИ',
                    message=f'Ваш код подтверждения: {code}. Действует 5 минут.',
                    from_email=None,
                    recipient_list=[user.email],
                    fail_silently=True,
                )
                return redirect('users:two_fa_verify')

            # Если 2FA не включена — сразу входим
            login(request, user)
            request.session.cycle_key()

            messages.success(request, f"С возвращением, {user.username}!")
            return redirect(reverse('home'))
        else:
            return render(request, self.template_name, {'form': form})


class TwoFAVerifyView(View):
    """Страница ввода 2FA кода после логина."""
    template_name = 'store/two_fa.html'

    def dispatch(self, request, *args, **kwargs):
        # Проверяем, что пользователь прошёл первую стадию логина
        user_id = request.session.get('2fa_user_id')
        timestamp = request.session.get('2fa_timestamp')
        if not user_id or not timestamp:
            return redirect('users:login')
        # Защита от повторного доступа — 10 минут
        if timezone.now().timestamp() - timestamp > 600:
            del request.session['2fa_user_id']
            del request.session['2fa_timestamp']
            return redirect('users:login')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        user_id = request.session.get('2fa_user_id')
        code = request.POST.get('code', '').strip()

        if not user_id or not code:
            messages.error(request, 'Некорректный запрос.')
            return redirect('users:login')

        user = get_object_or_404(User, id=user_id)

        # Проверяем код
        two_fa_code = TwoFACode.objects.filter(
            user=user,
            code=code,
            expires_at__gt=timezone.now()
        ).first()

        if not two_fa_code:
            messages.error(request, 'Неверный или истёкший код. Попробуйте снова.')
            return redirect('users:two_fa_verify')

        # Код верный — выполняем вход
        login(request, user)
        request.session.cycle_key()

        # Удаляем использованный код и данные 2FA из сессии
        two_fa_code.delete()
        del request.session['2fa_user_id']
        del request.session['2fa_timestamp']

        messages.success(request, f"С возвращением, {user.username}!")
        return redirect(reverse('home'))


def logout_view(request):
    logout(request)
    response = redirect('home')
    response.delete_cookie('sessionid')
    response.delete_cookie('csrftoken')
    return response


class ProfileView(LoginRequiredMixin, View):
    template_name = 'store/profile.html'
    login_url = '/users/login/'

    def get(self, request):
        user = request.user
        order_count = Order.objects.filter(user=user).count()
        try:
            ip_response = requests.get('http://ip-api.com/json/?fields=city', timeout=5)
            city = ip_response.json().get('city', 'Екатеринбург')
        except:
            city = 'Екатеринбург'
        return render(request, self.template_name, {
            'user': user, 'city': city, 'order_count': order_count
        })


class DeleteProfileView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        user = request.user
        try:
            user.delete()
            logout(request)
            messages.success(request, _("Ваш профиль был успешно удалён."))
        except Exception as e:
            messages.error(request, _("Ошибка при удалении профиля: {}").format(str(e)))
        return redirect('users:logout')

    def get(self, request, *args, **kwargs):
        return redirect('users:profile')


@login_required
def settings_view(request):
    user = request.user
    form = ProfileEditForm(instance=user)
    avatar_form = AvatarEditForm(instance=user)

    if request.method == 'POST':
        if 'save_profile' in request.POST:
            form = ProfileEditForm(request.POST, instance=user)
            if form.is_valid():
                form.save()
                messages.success(request, "Данные успешно обновлены.")
                return redirect('users:settings')
            else:
                messages.error(request, "Ошибка в данных профиля.")
        elif 'upload_avatar' in request.POST:
            avatar_form = AvatarEditForm(request.POST, request.FILES, instance=user)
            if avatar_form.is_valid():
                avatar_form.save()
                if user.avatar and user.avatar.name:
                    messages.success(request, "Аватар успешно обновлён.")
                else:
                    messages.error(request, "Ошибка сохранения аватара.")
            else:
                messages.error(request, f"Ошибка загрузки аватара: {avatar_form.errors}")
        elif 'toggle_2fa' in request.POST:
            # Вкл/выкл 2FA
            user.is_2fa_enabled = not user.is_2fa_enabled
            user.save()
            status = "включена" if user.is_2fa_enabled else "отключена"
            messages.success(request, f"Двухфакторная аутентификация {status}.")
            return redirect('users:settings')

    return render(request, 'store/settings.html', {
        'form': form, 'avatar_form': avatar_form, 'user': user
    })
