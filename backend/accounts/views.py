"""Simple username+password auth (session cookies). Superuser via createsuperuser sees all in /admin/."""
import uuid

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import permissions, serializers, views
from rest_framework.response import Response

from .models import Profile


class SignupSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(min_length=12, write_only=True)

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("username taken")
        return value

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data["username"], password=validated_data["password"]
        )
        Profile.objects.create(user=user, tenant_id=str(uuid.uuid4()))
        return user


class SignupView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        s = SignupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = s.save()
        login(request, user)
        return Response({"username": user.username})


class LoginView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        user = authenticate(
            request,
            username=request.data.get("username"),
            password=request.data.get("password"),
        )
        if user is None:
            return Response({"detail": "invalid credentials"}, status=401)
        login(request, user)
        return Response({"username": user.username})


class LogoutView(views.APIView):
    def post(self, request):
        logout(request)
        return Response({"ok": True})


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response({"ok": True})
