import copy
import hashlib
import json
from pathlib import Path
from uuid import UUID

from .config import ROOT

ASPECT_RATIOS = {"16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait Widescreen)"}
MEGAPIXELS = (0.4, 0.5, 0.6, 0.7, 0.8)
DURATIONS = (5, 8, 10)
PARAMETERS_CAPABILITY = "_generation_parameters_v1"
UPSCALE_CAPABILITY = "_upscale_media_v1"
MULTIREF_CAPABILITY = "_h3_multiref_v1"
MAX_REFERENCE_IMAGES = 9
# 85% of the verified 4096px output long edge; see docs/TEST-REPORT.md.
IMAGE_UPSCALE_MAX_LONG_EDGE = 3481


class WorkflowRegistry:
    def __init__(self, root: Path = ROOT / "workflows"):
        self.entries = {}
        for key, mode, prefix, resolution, output, title, seconds, ratio in [
            ("h3-t2v", "t2v", "140", "115", "92", "文生视频", 5, "16:9"),
            ("h3-i2v", "i2v", "146", "142", "141", "首图生成视频", 8, "9:16"),
        ]:
            raw = (root / f"{key}.json").read_bytes()
            self.entries[key] = {
                "id": key, "version": 1, "mode": mode, "name": title,
                "duration": seconds, "aspect_ratio": ratio, "fps": 24, "megapixels": 0.4,
                "turbo": mode == "i2v", "steps": 8 if mode == "i2v" else 20,
                "template_hash": hashlib.sha256(raw).hexdigest(),
                "template": json.loads(raw), "prefix": prefix,
                "resolution_node": resolution, "output_node": output,
                "parameter_options": {"aspect_ratio": list(ASPECT_RATIOS),
                                      "megapixels": list(MEGAPIXELS), "duration": list(DURATIONS)},
            }
        for key, mode, title, factor in [("vosr2-image", "image_upscale", "图像放大", 4),
                                         ("vosr2-video", "video_upscale", "视频放大", 2)]:
            raw = (root / f"{key}.json").read_bytes()
            self.entries[key] = {
                "id": key, "version": 1, "mode": mode, "name": title,
                "upscale": factor, "fps": 24 if mode == "video_upscale" else None,
                "template_hash": hashlib.sha256(raw).hexdigest(), "template": json.loads(raw),
                "output_node": "6", "input_node": "2", "upscale_node": "5" if factor == 4 else "8",
                "parameter_options": {"upscale": [4, 6, 8] if factor == 4 else [2]},
                "input_long_edge": 640 if factor == 2 else None,
            }
            if mode == "image_upscale":
                self.entries[key]["max_output_long_edge"] = IMAGE_UPSCALE_MAX_LONG_EDGE

        raw = (root / "h3-r2v.json").read_bytes()
        self.entries["h3-r2v"] = {
            "id": "h3-r2v", "version": 1, "mode": "r2v", "name": "多图参考",
            "duration": 5, "aspect_ratio": "16:9", "fps": 24, "megapixels": 0.4,
            "turbo": True, "steps": 4, "max_reference_images": MAX_REFERENCE_IMAGES,
            "min_reference_images": 2, "ref_image_size": "match",
            "template_hash": hashlib.sha256(raw).hexdigest(), "template": json.loads(raw),
            "resolution_node": "115", "output_node": "92", "reference_nodes": ["137", "139"],
            "parameter_options": {"aspect_ratio": list(ASPECT_RATIOS),
                                  "megapixels": list(MEGAPIXELS), "duration": list(DURATIONS)},
        }

    def public(self):
        hidden = {"template", "prefix", "resolution_node", "output_node", "input_node", "upscale_node", "reference_nodes"}
        return [{k: v for k, v in entry.items() if k not in hidden} for entry in self.entries.values()]

    def capabilities(self):
        return {**{key: entry["template_hash"] for key, entry in self.entries.items()},
                PARAMETERS_CAPABILITY: "1", UPSCALE_CAPABILITY: "1", MULTIREF_CAPABILITY: "1"}

    def parameters(self, key, aspect_ratio=None, megapixels=None, duration=None, upscale=None):
        entry = self.entries[key]
        if "upscale" in entry:
            if any(v is not None for v in (aspect_ratio, megapixels, duration)):
                raise ValueError("generation options are not accepted for upscale")
            value = entry["upscale"] if upscale is None else upscale
            if value not in entry["parameter_options"]["upscale"]:
                raise ValueError("invalid upscale")
            return {"upscale": value}
        if upscale is not None:
            raise ValueError("upscale not accepted for generation")
        params = {"aspect_ratio": aspect_ratio if aspect_ratio is not None else entry["aspect_ratio"],
                  "megapixels": megapixels if megapixels is not None else entry["megapixels"],
                  "duration": duration if duration is not None else entry["duration"]}
        for field, options in entry["parameter_options"].items():
            if params[field] not in options:
                raise ValueError(f"invalid {field}")
        return params

    def check_installation(self, objects):
        """Check fixed node/model selections against the installed ComfyUI catalog."""
        result = {}
        for key, entry in self.entries.items():
            missing, choices = [], []
            for node_id, node in entry["template"].items():
                definition = objects.get(node["class_type"])
                if definition is None:
                    missing.append(node["class_type"])
                    continue
                inputs = definition.get("input", {})
                allowed = {**inputs.get("required", {}), **inputs.get("optional", {})}
                for field, value in node["inputs"].items():
                    # This value is replaced with the assigned upload before submission.
                    if ((entry["mode"] == "i2v" and node_id == "147" and field == "image")
                            or (node_id in entry.get("reference_nodes", []) and field == "image")
                            or (node_id == entry.get("input_node") and field in {"image", "video"})):
                        continue
                    spec = allowed.get(field)
                    options = spec[0] if spec and isinstance(spec[0], list) else (
                        spec[1].get("options") if spec and len(spec) > 1 and isinstance(spec[1], dict) else None)
                    if options and isinstance(options[0], dict):
                        options = [option["key"] for option in options]
                    if options is not None and not isinstance(value, list) and value not in options:
                        choices.append({"node": node_id, "field": field, "value": value})
            result[key] = {"missing_nodes": sorted(set(missing)), "invalid_choices": choices}
        return result

    def build(self, key: str, prompt: str, seed: str, job_id: str, attempt_id: str,
              input_name: str | list[str] | None = None, parameters: dict | None = None):
        entry = self.entries[key]
        job_id, attempt_id = str(UUID(job_id)), str(UUID(attempt_id))
        if not (0 <= int(seed) <= 2**63 - 1):
            raise ValueError("invalid seed")
        if not prompt.strip() or len(prompt) > 6000 or len(prompt.encode()) > 24576:
            raise ValueError("invalid prompt")
        workflow = copy.deepcopy(entry["template"])
        selected = self.parameters(key, **(parameters or {}))
        if entry["mode"] == "r2v":
            if not isinstance(input_name, list) or not 2 <= len(input_name) <= MAX_REFERENCE_IMAGES:
                raise ValueError("reference workflow needs 2 to 9 assigned images")
            expected = [f"webplatform/{job_id}/reference-{i + 1}.jpg" for i in range(len(input_name))]
            if input_name != expected:
                raise ValueError("references must be assigned job images in order")
            for node_id in entry["reference_nodes"]:
                workflow.pop(node_id)
            reference = workflow["136"]["inputs"]
            for field in list(reference):
                if field.startswith("ref_images."):
                    del reference[field]
            for index, name in enumerate(expected):
                node_id = f"reference-{index + 1}"
                workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": name}}
                reference[f"ref_images.ref_image_{index}"] = [node_id, 0]
            workflow["115"]["inputs"].update(aspect_ratio=ASPECT_RATIOS[selected["aspect_ratio"]], megapixels=selected["megapixels"])
            workflow["132"]["inputs"]["value"] = selected["duration"]
            reference["prompt"] = prompt
            workflow["129"]["inputs"]["noise_seed"] = int(seed)
            workflow["92"]["inputs"]["filename_prefix"] = f"webplatform/{job_id}/{attempt_id}/result"
            return workflow
        if "upscale" in entry:
            expected = f"webplatform/{job_id}/input.{'mp4' if entry['mode'] == 'video_upscale' else 'jpg'}"
            if input_name != expected:
                raise ValueError("input must be assigned job media")
            workflow[entry["input_node"]]["inputs"]["video" if entry["mode"] == "video_upscale" else "image"] = expected
            workflow["7" if entry["mode"] == "image_upscale" else entry["upscale_node"]]["inputs"][
                "value" if entry["mode"] == "image_upscale" else "upscale"] = selected["upscale"]
            workflow[entry["upscale_node"]]["inputs"]["seed"] = int(seed)
            workflow[entry["output_node"]]["inputs"]["filename_prefix"] = f"webplatform/{job_id}/{attempt_id}/result"
            return workflow
        p = entry["prefix"]
        workflow[entry["resolution_node"]]["inputs"].update(
            aspect_ratio=ASPECT_RATIOS[selected["aspect_ratio"]], megapixels=selected["megapixels"])
        workflow[f"{p}:133"]["inputs"]["value"] = selected["duration"]
        workflow[f"{p}:131"]["inputs"]["prompt"] = prompt
        workflow[f"{p}:129"]["inputs"]["noise_seed"] = int(seed)
        workflow[entry["output_node"]]["inputs"]["filename_prefix"] = (
            f"webplatform/{job_id}/{attempt_id}/result"
        )
        if entry["mode"] == "i2v":
            expected = f"webplatform/{job_id}/input.jpg"
            if input_name != expected:
                raise ValueError("input must be the assigned job's normalized image")
            workflow["147"]["inputs"]["image"] = expected
        elif input_name is not None:
            raise ValueError("text workflow does not accept an input")
        return workflow
