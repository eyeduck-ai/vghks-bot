"""OCT names shared by order classification and IVI display."""
from __future__ import annotations

import re

from .retina_download.orders import selection_key

# Apply the same punctuation and full-width folding as IVI. Do not match
# "Octopus" visual fields, drug names such as "Octreotide", or embedded codes.
_OCT = re.compile(r"(?<![a-z0-9])(?:micro ?sonography|oct|optical coherence tomography|光學同調斷層)(?![a-z0-9])")


def is_oct(name: str) -> bool:
    return isinstance(name, str) and bool(_OCT.search(selection_key(name)))
