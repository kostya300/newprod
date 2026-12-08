import hashlib
from django.conf import settings
from django.shortcuts import redirect
from django.contrib.auth import get_user_model, logout

User = get_user_model()


class SessionBindingMiddleware:
    """Привязывает сессию к User-Agent + IP. Защищает от session hijacking."""
    def __init__(self, get_response):
        self.get_response = get_response

    def _get_fingerprint(self, request):
        ua = request.META.get('HTTP_USER_AGENT', '')
        ip = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip() or request.META.get('REMOTE_ADDR', '')
        raw = f"{ua}|{ip}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def __call__(self, request):
        if request.user.is_authenticated:
            fingerprint = self._get_fingerprint(request)
            stored_fp = request.session.get('_session_fingerprint')

            if stored_fp and stored_fp != fingerprint:
                logout(request)
                request.session.flush()
                return redirect('users:login')

            if not stored_fp:
                request.session['_session_fingerprint'] = fingerprint

        response = self.get_response(request)
        return response
