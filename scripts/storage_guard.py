"""Read-only capacity guard for explicitly launched Starlight bulk writes."""
from pathlib import Path
import os

GIB=1024**3
ROOT_RESERVE=8*GIB
OTHER_RESERVE=2*GIB

def existing_parent(path):
    p=Path(path).expanduser().absolute()
    while not p.exists():
        if p==p.parent:raise RuntimeError("Destination filesystem unavailable")
        p=p.parent
    return p

def free_bytes(path):
    s=os.statvfs(path)
    return s.f_bavail*s.f_frsize

def require_space(destination,bytes_needed=0):
    if type(bytes_needed) is not int or bytes_needed<0:raise ValueError("Invalid storage budget")
    parent=existing_parent(destination)
    same=os.stat(parent).st_dev==os.stat("/").st_dev
    required=ROOT_RESERVE+(bytes_needed if same else 0)
    root_free=free_bytes("/")
    if root_free<required:
        raise RuntimeError(f"Bulk write blocked: root free {root_free/GIB:.2f} GiB; need {required/GIB:.2f} GiB including reserve. No files were deleted.")
    if not same:
        free=free_bytes(parent)
        if free<bytes_needed+OTHER_RESERVE:
            raise RuntimeError(f"Bulk write blocked: destination free {free/GIB:.2f} GiB; need {(bytes_needed+OTHER_RESERVE)/GIB:.2f} GiB including reserve.")
    return {"root_free_bytes":root_free,"root_reserve_bytes":ROOT_RESERVE}
