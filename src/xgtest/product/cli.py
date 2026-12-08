"""CLI adapter for the Test Product Layer: define and start a test mission."""
import json
from pathlib import Path

from xgtest.ai.controller import JobController
from xgtest.product.mission_service import MissionService
from xgtest.product.capabilities import load_module_capabilities, scope_summary, verify


def register(commands, root):
    parser = commands.add_parser("mission", help="Define and start test missions (why/what to test)")
    parser.add_argument("--runtime-profile", type=Path)
    sub = parser.add_subparsers(dest="mission_command", required=True)
    create = sub.add_parser("create", help="Create a READY mission from a definition file")
    create.add_argument("--request", type=Path, required=True)
    sub.add_parser("list")
    for name in ("show", "start", "explore"):
        sub.add_parser(name).add_argument("mission_id")

    def handle(args):
        service = MissionService(root, JobController(root, args.runtime_profile))
        try:
            name = args.mission_command
            if name == "create":
                value = service.create(json.loads(args.request.read_text(encoding="utf-8-sig")))
            elif name == "list":
                value = {"items": service.store.list()}
            elif name == "show":
                value = service.view(args.mission_id)
            elif name == "explore":
                value = service.exploration(args.mission_id)
            else:
                value = service.start(args.mission_id)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
            return 2
    parser.set_defaults(handler=handle)

    capability = commands.add_parser("capability", help="Show and verify the module capability manifest")
    capability_sub = capability.add_subparsers(dest="capability_command", required=True)
    for name in ("show", "verify"):
        sub_parser = capability_sub.add_parser(name)
        sub_parser.add_argument("--module", default="query")

    def handle_capability(args):
        try:
            if args.capability_command == "verify":
                errors = verify(root, args.module)
                print(json.dumps({"status": "PASS" if not errors else "FAIL", "errors": errors}, ensure_ascii=False))
                return 0 if not errors else 1
            capabilities = load_module_capabilities(root, args.module)
            value = scope_summary(capabilities, [item.id for item in capabilities.required],
                                  excluded=[])
            value["items"] = [item.model_dump(mode="json") for item in capabilities.items]
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
            return 2
    capability.set_defaults(handler=handle_capability)
