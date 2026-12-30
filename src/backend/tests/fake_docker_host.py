"""An in-memory Docker host that answers the argv forms of the upgrade cleanup.

Lists print ids only (`-q`); details come from `inspect` as JSON.
"""

from __future__ import annotations

import hashlib
import json

MANAGED = {"openfactory.managed": "true"}
PROJECT_LABEL = "com.docker.compose.project"
KINDS = ("container", "network", "volume", "image")
LIST_FLAGS = {"-q", "--quiet", "--no-trunc", "-a", "--all"}

Answer = tuple[int, str, str]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _labels(obj: dict) -> dict:
    return obj["Config"]["Labels"] if "Config" in obj else obj["Labels"]


def _names(obj: dict) -> list[str]:
    if "RepoTags" in obj:
        return [*obj["RepoTags"], *obj["RepoDigests"]]
    return [obj["Name"].lstrip("/")]


def _matches(obj: dict, ref: str) -> bool:
    bare = obj.get("Id", "").removeprefix("sha256:")
    wanted = ref.removeprefix("sha256:")
    return ref in _names(obj) or (len(wanted) >= 12 and bare.startswith(wanted))


def _has_label(obj: dict, wanted: str) -> bool:
    key, separator, value = wanted.partition("=")
    labels = _labels(obj)
    return key in labels and (not separator or labels[key] == value)


def _parse_list(args: tuple[str, ...]) -> tuple[set[str], list[tuple[str, str]]] | None:
    """Flags and `--filter key=value` pairs, or None for anything else."""
    flags: set[str] = set()
    filters: list[tuple[str, str]] = []
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--filter" and rest:
            key, _, value = rest.pop(0).partition("=")
            filters.append((key, value))
        elif arg in LIST_FLAGS:
            flags.add(arg)
        else:
            return None
    if not flags & {"-q", "--quiet"} or {key for key, _ in filters} - {"label", "status", "dangling"}:
        return None
    return flags, filters


def _running(containers: list[dict]) -> list[dict]:
    return [c for c in containers if c["State"]["Running"]]


def _using_image(containers: list[dict], image: dict) -> list[dict]:
    return [c for c in containers if c["Image"] == image["Id"]]


def _mounting(containers: list[dict], volume: dict) -> list[dict]:
    return [c for c in containers if volume["Name"] in [m["Name"] for m in c["Mounts"]]]


def _attached_to(containers: list[dict], network: dict) -> list[dict]:
    """Only a running container holds on to its network."""
    return [c for c in _running(containers) if network["Name"] in c["NetworkSettings"]["Networks"]]


def _visible(kind: str, objects: list[dict], flags: set[str], statuses: set[str]) -> list[dict]:
    """Like `docker ps`: stopped containers show only when asked for."""
    every = bool(flags & {"-a", "--all"}) or bool(statuses) or kind != "container"
    return objects if every else _running(objects)


def _with_status(objects: list[dict], statuses: set[str]) -> list[dict]:
    if not statuses:
        return objects
    return [obj for obj in objects if obj["State"]["Status"] in statuses]


class FakeDockerHost:
    """Containers, networks, volumes and images, with Docker's refusals."""

    def __init__(self) -> None:
        self.objects: dict[str, list[dict]] = {kind: [] for kind in KINDS}
        self.calls: list[tuple[str, ...]] = []
        self.unknown: list[tuple[str, ...]] = []
        # Every `rm` attempt as (kind, name), and what each removed name was known as.
        self.attempts: list[tuple[str, str]] = []
        self.gone: dict[str, set[str]] = {}
        # name -> [how many more times to refuse, stderr]
        self.refusals: dict[str, list] = {}
        self.on_remove = lambda: None

    def add_image(self, ref: str, layers: list[str], labels=MANAGED, parent: str = "") -> None:
        by_digest = "@" in ref
        self.objects["image"].append(
            {
                "Id": f"sha256:{_digest(ref)}",
                "RepoTags": [] if by_digest else [ref],
                "RepoDigests": [ref] if by_digest else [],
                "Config": {"Labels": dict(labels)},
                "RootFS": {"Type": "layers", "Layers": list(layers)},
                "Parent": self.find("image", parent)["Id"] if parent else "",
            }
        )

    def add_container(self, name: str, image: str, labels: dict, *, running: bool = False) -> None:
        self.objects["container"].append(
            {
                "Id": _digest(f"container {name}"),
                "Name": f"/{name}",
                "Image": self.find("image", image)["Id"],
                "Config": {"Image": image, "Labels": dict(labels)},
                "State": {"Status": "running" if running else "exited", "Running": running},
                "Mounts": [],
                "NetworkSettings": {"Networks": {}},
            }
        )

    def add_network(self, name: str, labels: dict) -> None:
        network = {"Id": _digest(f"network {name}"), "Name": name, "Labels": dict(labels)}
        self.objects["network"].append(network)

    def add_volume(self, name: str, labels: dict) -> None:
        self.objects["volume"].append({"Name": name, "Labels": dict(labels)})

    def connect(self, container: str, network: str) -> None:
        networks = self.find("container", container)["NetworkSettings"]["Networks"]
        networks[network] = {"NetworkID": self.find("network", network)["Id"]}

    def mount(self, container: str, volume: str) -> None:
        mounts = self.find("container", container)["Mounts"]
        mounts.append({"Type": "volume", "Name": volume})

    def find(self, kind: str, ref: str) -> dict | None:
        return next((obj for obj in self.objects[kind] if _matches(obj, ref)), None)

    def names(self, kind: str) -> set[str]:
        return {name for obj in self.objects[kind] for name in _names(obj)}

    async def __call__(self, argv: tuple[str, ...]) -> Answer:
        self.calls.append(tuple(argv))
        head, rest = argv[0], tuple(argv[1:])
        if head == "ps":
            return self._list("container", rest)
        if head == "inspect":
            return self._inspect(KINDS, rest)
        if head in KINDS and rest:
            return self._subcommand(head, rest[0], rest[1:])
        return self._unsupported()

    def _unsupported(self) -> Answer:
        self.unknown.append(self.calls[-1])
        return 1, "", "unsupported by the fake docker host"

    def _subcommand(self, kind: str, verb: str, args: tuple[str, ...]) -> Answer:
        if verb == "inspect":
            return self._inspect((kind,), args)
        if verb == "ls" and kind != "container":
            return self._list(kind, args)
        if verb == "rm" and len(args) == 1:
            return self._remove(kind, args[0])
        return self._unsupported()

    def _inspect(self, kinds: tuple[str, ...], refs: tuple[str, ...]) -> Answer:
        if not refs or any(ref.startswith("-") for ref in refs):
            return self._unsupported()
        found, missing = [], []
        for ref in refs:
            matches = [(kind, self.find(kind, ref)) for kind in kinds]
            hit = next(((kind, obj) for kind, obj in matches if obj), None)
            if hit:
                found.append(self._described(*hit))
            else:
                missing.append(f"Error: No such object: {ref}")
        return (1 if missing else 0), json.dumps(found), "\n".join(missing)

    def _described(self, kind: str, obj: dict) -> dict:
        if kind != "network":
            return obj
        attached = {
            user["Id"]: {"Name": user["Name"].lstrip("/")} for user in self._users(kind, obj)
        }
        return {**obj, "Containers": attached}

    def _users(self, kind: str, obj: dict) -> list[dict]:
        """The containers that make Docker refuse to remove `obj`."""
        containers = self.objects["container"]
        if kind == "container":
            return _running([obj])
        if kind == "image":
            return _using_image(containers, obj)
        if kind == "volume":
            return _mounting(containers, obj)
        return _attached_to(containers, obj)

    def _list(self, kind: str, args: tuple[str, ...]) -> Answer:
        parsed = _parse_list(args)
        if parsed is None:
            return self._unsupported()
        flags, filters = parsed
        statuses = {value for key, value in filters if key == "status"}
        shown = _visible(kind, self.objects[kind], flags, statuses)
        shown = _with_status(shown, statuses)
        matching = [obj for obj in shown if self._passes(kind, obj, filters)]
        return 0, "".join(f"{obj.get('Id', obj.get('Name'))}\n" for obj in matching), ""

    def _passes(self, kind: str, obj: dict, filters: list[tuple[str, str]]) -> bool:
        for key, value in filters:
            if key == "label" and not _has_label(obj, value):
                return False
            if key == "dangling" and self._dangling(kind, obj) != (value == "true"):
                return False
        return True

    def _dangling(self, kind: str, obj: dict) -> bool:
        if kind == "image":
            return not obj["RepoTags"]
        return not self._users(kind, obj)

    def _remove(self, kind: str, ref: str) -> Answer:
        obj = self.find(kind, ref)
        if obj is None:
            return 1, "", f"Error: No such {kind}: {ref}"
        name = _names(obj)[0]
        self.attempts.append((kind, name))
        self.on_remove()
        refusal = self.refusals.get(name)
        if refusal and refusal[0] > 0:
            refusal[0] -= 1
            return 1, "", refusal[1]
        if kind == "image" and len(obj["RepoTags"]) > 1:
            return self._untag(obj, ref)
        if self._users(kind, obj) or self._has_child(kind, obj):
            return 1, "", f"conflict: unable to remove {ref}: {kind} is in use"
        self.objects[kind].remove(obj)
        self.gone[name] = {*_names(obj), obj.get("Id", name).removeprefix("sha256:")[:12]}
        return 0, f"{ref}\n", ""

    def _has_child(self, kind: str, obj: dict) -> bool:
        return kind == "image" and any(i["Parent"] == obj["Id"] for i in self.objects["image"])

    def _untag(self, image: dict, ref: str) -> Answer:
        if ref not in image["RepoTags"]:
            return 1, "", f"conflict: unable to delete {ref} (must be forced)"
        image["RepoTags"].remove(ref)
        return 0, f"Untagged: {ref}\n", ""
