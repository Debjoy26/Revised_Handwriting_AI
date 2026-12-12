from django.urls import path
from . import views

urlpatterns = [
    path("spelling/check/", views.CheckView.as_view()),
    path("spelling/region/", views.RegionCheckView.as_view()),
    path("spelling/suggest/", views.SuggestView.as_view()),
    path("spelling/words/", views.WordsView.as_view()),
]
