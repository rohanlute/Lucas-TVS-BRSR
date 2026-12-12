from django import template

register = template.Library()

@register.filter
def has_perm(user, permission_code):
    """Check a role permission using the same rules as BRSR views."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser or getattr(user, "is_super_admin", False):
        return True
    role = getattr(user, "role", None)
    if not role:
        return False
    return role.permissions.filter(code=permission_code).exists()
