"""Project reference labels shared by checks and storyboard review."""
import re


def summary(brief):
    entries = []
    for ref in brief.references:
        if ref.status != "missing":
            continue
        scenes = [s.scene_id for s in brief.script.scenes if ref.id in s.refs]
        numbers = [re.fullmatch(r"Scene_(\d+)", name, re.I) for name in scenes]
        if scenes and all(numbers):
            label = ("Scene " if len(scenes) == 1 else "Scenes ") + ", ".join(m.group(1) for m in numbers)
        else:
            label = ", ".join(s.replace("_", " ") for s in scenes)
        entries.append(ref.description + (f" ({label})" if label else ""))
    return "References needed: " + ", ".join(entries) if entries else ""


def scene_reference_flag(brief, scene):
    """Use the project inventory as the source of reference status and identity."""
    inventory = {ref.id: ref for ref in brief.references}
    refs = [inventory[ref_id] for ref_id in scene.refs if ref_id in inventory]
    unknown = [ref_id for ref_id in scene.refs if ref_id not in inventory]
    needed = any(ref.status == "missing" for ref in refs) or bool(unknown)
    details = [f"{ref.id} ({ref.status}): {ref.description}" for ref in refs]
    details += [f"{ref_id} (missing: undeclared)" for ref_id in unknown]
    flag = "References needed" if needed else "References not needed"
    return flag + (": " + "; ".join(details) if details else " (no scene references)")
