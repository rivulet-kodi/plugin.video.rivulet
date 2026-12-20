# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Client for the Stremio account API (https://api.strem.io).

Pure Python -- no ``xbmc*`` imports. Every call is a POST to
``https://api.strem.io/api/<method>`` with a JSON body, mirroring
stremio-core's ``APIRequest``/``DatastoreRequest`` wire format
(src/types/api/{request,response}.rs -- verified against stremio-core's
own unit test fixtures in src/unit_tests/ctx/authenticate.rs; refs re-verified
against stremio-core 0.71.2, 5cddc90a). The server
answers with either ``{"result": ...}`` or ``{"error": {"message": ...,
"code": ...}}``.

``requests`` is imported lazily inside :meth:`StremioAPI._call` so this
module stays importable (and unit-testable) even where the dependency
isn't installed yet.
"""

API_URL = "https://api.strem.io"
DEFAULT_TIMEOUT = 15


class ApiError(Exception):
    """Raised for any failed call to the Stremio API.

    Covers both explicit ``{"error": ...}`` responses from the server and
    network-level failures (timeout, connection refused, malformed JSON),
    so callers only ever need to catch one exception type.

    ``status_code`` carries the HTTP status of the response that triggered
    ``response.raise_for_status()`` (e.g. 401/403 for an ``authKey`` that
    was invalidated server-side). It's ``None`` for connection-level
    failures (timeout, DNS, refused) and for JSON-decode errors, neither of
    which has an HTTP response to read a status from. The JSON error
    envelope's own ``code`` field is a raw, undocumented ``u64`` on the
    wire (see module docstring) and is deliberately NOT folded into
    ``status_code``/``is_auth_error`` below.
    """

    def __init__(self, message, code=None, status_code=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code

    @property
    def is_auth_error(self):
        """True when the HTTP status says the ``authKey`` itself is no
        longer valid (401 Unauthorized / 403 Forbidden) rather than a
        transient network/server problem -- the conventional REST signal
        for "this credential is no longer valid", regardless of the JSON
        body's own (undocumented) error scheme."""
        return self.status_code in (401, 403)


def can_manage_addons(auth):
    """Whether the logged-in profile may write the addon collection.

    Mirrors stremio-core 0.71.2 `can_manage_addons`
    (src/models/ctx/update_profile.rs:705, 5cddc90a): true without
    auth; otherwise `user.premium_prefs.userProfiles[user._id]
    .canManageAddons`, defaulting to true when any link is absent.
    Upstream refuses SetAddons/AddAddon/RemoveAddon (`AddonAction`,
    src/types/api/request.rs:50) when it is false.
    """
    user = auth.get("user") if isinstance(auth, dict) else None
    if not isinstance(user, dict):
        return True
    prefs = user.get("premium_prefs")
    profiles = prefs.get("userProfiles") if isinstance(prefs, dict) else None
    data = profiles.get(user.get("_id")) if isinstance(profiles, dict) else None
    if not isinstance(data, dict):
        return True
    return data.get("canManageAddons") is not False



class StremioAPI:
    """Thin client for the Stremio account/sync API."""

    def __init__(self, base_url=API_URL, timeout=DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        #: One requests.Session() per client instance (mirrors AddonClient
        #: in addons.py). Public/not-prefixed so callers/tests can
        #: substitute it directly. Created lazily on first _call() rather
        #: than here, since `requests` itself is only imported lazily
        #: inside _call (module docstring) -- eagerly creating a real
        #: Session in __init__ would defeat that "importable without the
        #: dependency" guarantee.
        self.session = None

    def _call(self, method, payload):
        import requests

        if self.session is None:
            self.session = requests.Session()

        url = "%s/api/%s" % (self.base_url, method)
        try:
            response = self.session.post(url, json=payload, timeout=self.timeout)
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            raise ApiError(str(exc), status_code=status_code)
        except ValueError as exc:
            raise ApiError("invalid API response: %s" % exc)

        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            if isinstance(error, dict):
                raise ApiError(error.get("message", "unknown API error"), error.get("code"))
            raise ApiError(str(error))
        if isinstance(data, dict) and "result" in data:
            return data["result"]
        return data

    def login(self, email, password):
        """Log in with email/password, returning ``{"authKey", "user"}``."""
        return self._call(
            "login",
            {
                "type": "Login",
                "email": email,
                "password": password,
                "facebook": False,
            },
        )

    def get_user(self, auth_key):
        """The account behind ``auth_key`` (``email``, ``_id``, ...).

        The phone sign-in (``lib.stremio.linklogin``) yields only the key;
        this fills in the user the status line and sync read.
        """
        return self._call("getUser", {"type": "GetUser", "authKey": auth_key})

    def logout(self, auth_key):
        """Invalidate ``auth_key`` server-side."""
        self._call("logout", {"type": "Logout", "authKey": auth_key})

    def addon_collection_get(self, auth_key):
        """Return the user's synced addon descriptors."""
        result = self._call(
            "addonCollectionGet",
            {"type": "AddonCollectionGet", "authKey": auth_key, "update": True},
        )
        if isinstance(result, dict):
            return result.get("addons", []) or []
        return []

    def addon_collection_set(self, auth_key, addons):
        """Replace the user's synced addon collection with ``addons``."""
        self._call(
            "addonCollectionSet",
            {"type": "AddonCollectionSet", "authKey": auth_key, "addons": list(addons)},
        )

    def datastore_get(self, auth_key, collection="libraryItem", ids=None, all=True):
        """Fetch datastore records (library items) for `collection`."""
        result = self._call(
            "datastoreGet",
            {
                "authKey": auth_key,
                "collection": collection,
                "ids": list(ids) if ids else [],
                "all": bool(all),
            },
        )
        return result if isinstance(result, list) else []

    def datastore_put(self, auth_key, changes, collection="libraryItem"):
        """Push local libraryItem changes to the account datastore.

        `changes` is an iterable of already-built LibraryItem dicts (see
        `lib.library.build_library_item`/`lib.library.merge_playback`) --
        this method only wraps them in the `datastorePut` envelope. Wire
        shape pinned by stremio-core's own unit test fixture
        (src/unit_tests/ctx/add_to_library.rs:33):
            POST /api/datastorePut
            {"authKey": ..., "collection": ..., "changes": [...]}
        """
        self._call(
            "datastorePut",
            {"authKey": auth_key, "collection": collection, "changes": list(changes)},
        )

    def datastore_meta(self, auth_key, collection="libraryItem"):
        """Fetch modification metadata for every record in `collection`,
        without downloading full records -- `[[id, mtime_epoch_ms], ...]`.

        `datastoreMeta` takes no body fields beyond authKey/collection
        (src/types/api/request.rs:499's `DatastoreCommand::Meta` unit
        variant, confirmed by the pinned
        `{"authKey":"auth_key","collection":"libraryItem"}` body in
        src/unit_tests/ctx/sync_library_with_api.rs:148-150). Each
        response entry is a plain 2-element JSON array on the wire --
        stremio-core deserializes it as the tuple struct
        `LibraryItemModified(String, DateTime<Utc>)` with
        `#[serde(with = "ts_milliseconds")]` (src/types/api/response.rs:
        83-86), i.e. the second element is milliseconds-since-epoch, not
        an ISO string.
        """
        result = self._call("datastoreMeta", {"authKey": auth_key, "collection": collection})
        return result if isinstance(result, list) else []

    def get_library_item(self, auth_key, item_id, collection="libraryItem"):
        """Fetch exactly one `collection` record by id, or `None` when the
        account has no record for it yet (never watched, never added).

        Thin wrapper over `datastore_get(all=False)`'s single-id shape --
        the same `ids=[...]`/`all=False` call `lib.service_runner` already
        builds inline (to seed a merge before its own `datastore_put`);
        factored out here so a single-item read site (this method's other
        caller, `lib.ui.detailwindow`'s library context menu, which needs
        to know the CURRENT state before offering "Add"/"Remove" wording)
        doesn't re-write that same list-then-index dance.
        """
        items = self.datastore_get(auth_key, collection=collection, ids=[item_id], all=False)
        return items[0] if items else None

    def put_library_item(self, auth_key, item, collection="libraryItem"):
        """Push exactly one already-built LibraryItem (see
        `lib.library.build_library_item`/`library_add_payload`/
        `library_remove_payload`/`mark_watched_payload`).

        Thin wrapper over `datastore_put`'s `[changes]` list shape for the
        single-item write path -- `lib.ui.detailwindow`'s Add/Remove
        library and Mark (un)watched actions each push exactly one
        record at a time, never a batch.
        """
        self.datastore_put(auth_key, [item], collection=collection)
