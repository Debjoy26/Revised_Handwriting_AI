from django.urls import path
from . import views

urlpatterns = [
    path("documents/", views.DocumentListCreate.as_view()),
    path("documents/<uuid:pk>/", views.DocumentDetail.as_view()),
    path("pages/<uuid:pk>/", views.PageUpdate.as_view()),
]
