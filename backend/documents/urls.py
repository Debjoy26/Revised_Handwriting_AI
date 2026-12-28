from django.urls import path
from . import ops, views

urlpatterns = [
    path("ops/metrics/", ops.OpsMetricsView.as_view()),
    path("documents/", views.DocumentListCreate.as_view()),
    path("documents/<uuid:pk>/", views.DocumentDetail.as_view()),
    path("identity/", views.IdentityView.as_view()),
    path("documents/<uuid:pk>/move/", views.DocumentMovePage.as_view()),
    path("documents/<uuid:pk>/delete/", views.DocumentDelete.as_view()),
    path("documents/<uuid:pk>/export/", views.DocumentExport.as_view()),
    path("documents/<uuid:pk>/eval/", views.DocumentEval.as_view()),
    path("pages/<uuid:pk>/", views.PageUpdate.as_view()),
    path("pages/<uuid:pk>/delete/", views.PageDelete.as_view()),
    path("pages/<uuid:pk>/restore/", views.PageRestore.as_view()),
    path("pages/<uuid:pk>/reextract/", views.PageReextract.as_view()),
    path("pages/<uuid:pk>/recognize/", views.PageRecognize.as_view()),
    path("pages/<uuid:pk>/prep/", views.PagePrepUpdate.as_view()),
    path("pages/<uuid:pk>/working-image/", views.PageWorkingImage.as_view()),
    path("jobs/status/", views.JobsBatchStatusView.as_view()),
    path("jobs/<uuid:pk>/", views.JobStatusView.as_view()),
    path("pages/<uuid:pk>/reread-all/", views.PageRegionRereadAll.as_view()),
    path("pages/<uuid:pk>/regions/add/", views.PageRegionAdd.as_view()),
    path("pages/<uuid:pk>/regions/<int:idx>/crop/", views.PageRegionCrop.as_view()),
    path("pages/<uuid:pk>/regions/<int:idx>/reread/", views.PageRegionReread.as_view()),
    path("pages/<uuid:pk>/regions/<int:idx>/ignore/", views.PageRegionIgnore.as_view()),
]
