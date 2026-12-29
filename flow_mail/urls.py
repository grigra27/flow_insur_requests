from django.urls import path

from . import views

app_name = 'flow_mail'
urlpatterns = [
    path('request/<int:pk>/', views.editor, name='editor'),
    path('request/<int:pk>/upload/', views.upload, name='upload'),
    path('request/<int:pk>/retry/<uuid:previous_id>/', views.editor, name='retry'),
    path('request/<int:pk>/history/', views.history, name='history'),
    path('decision/<int:pk>/', views.decision, name='decision'),
    path('group/<uuid:pk>/', views.detail, name='detail'),
    path('group/<uuid:pk>/action/', views.action, name='action'),
    path('group/<uuid:pk>/cancel/<uuid:operation_id>/', views.action, name='cancel'),
    path('letter/<uuid:pk>/file/<uuid:file_id>/', views.download, name='download'),
]
