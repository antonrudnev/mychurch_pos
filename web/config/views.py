from cachalot.api import invalidate
from cachalot.settings import cachalot_settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST
from integrations.models import IncomingDocument
from integrations.services.azbyka_calendar import get_today_calendar_widget

from config.forms import CaseInsensitiveUserCreationForm


def register_view(request):
    if request.user.is_authenticated:
        return redirect('welcome_landing') 
        
    if request.method == 'POST':
        form = CaseInsensitiveUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect('welcome_landing') 
    else:
        form = CaseInsensitiveUserCreationForm()
        
    return render(request, 'registration/register.html', {'form': form})

def welcome_landing_view(request):
    return render(request, 'welcome/landing.html', {
        "calendar_widget": get_today_calendar_widget(),})

# Обработчик ошибки 404
def custom_page_not_found_view(request, exception):

    # Автоматически перенаправляем на страницу приветствия welcome_landing
    return redirect('welcome_landing')


@login_required
@require_POST
def sync_incoming_cache_api(request):

    with cachalot_settings(CACHALOT_ENABLED=False):
        latest_doc = (
            IncomingDocument.objects.order_by("-created_at", "-id")
            .values("id", "status")
            .first()
        )

    current_state = f"{latest_doc['id']}:{latest_doc['status']}" if latest_doc else "empty"
    last_known_state = cache.get("latest_incoming_doc_state")

    if current_state != last_known_state:
        invalidate(
            "integrations_incomingdocument",
            "transactions_incomingtransaction",
        )
        cache.set("latest_incoming_doc_state", current_state, timeout=86400)
        return JsonResponse({"updated": True})

    return JsonResponse({"updated": False})