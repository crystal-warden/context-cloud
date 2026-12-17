"""What Django's generated related manager classes define themselves.

When a model is the target of a `ForeignKey` or `ManyToManyField`, Django builds the reverse or forward accessor's manager
at run time as a subclass of the model's default manager class (`create_reverse_many_to_one_manager`,
`create_forward_many_to_many_manager` in `django/db/models/fields/related_descriptors.py`). That subclass defines the
methods below, so `self.get_queryset()` in a method of a workspace manager runs the related manager's `get_queryset`, not the
workspace class's own, whenever the manager was reached through a related accessor. No class of the workspace is that
subclass, so the walk over the workspace's classes cannot see it.

The names are the methods defined in the bodies of those two classes in Django 6.1, the union over both. The test
`tests/test_manager_hooks.py` checks them against the Django of an environment when one is given
(`CONTEXTCLOUD_DJANGO_SOURCE`, the folder holding `django/`), which is the authority.
"""
from __future__ import annotations

MANAGER_BASES = frozenset(("django.db.models.manager.Manager", "django.db.models.manager.BaseManager",
                           "django.db.models.Manager"))

RELATED_MANAGER_METHODS = frozenset((
    "_add_items", "_apply_rel_filters", "_build_remove_filters", "_check_fk_val", "_clear", "_get_add_plan",
    "_get_missing_target_ids", "_get_target_ids", "_remove_items", "_remove_prefetched_objects", "aadd", "aclear",
    "acreate", "add", "aget_or_create", "aremove", "aset", "aupdate_or_create", "clear", "constrained_target", "count",
    "create", "exists", "get_or_create", "get_prefetch_cache", "get_prefetch_querysets", "get_queryset", "remove", "set",
    "update_or_create"))
