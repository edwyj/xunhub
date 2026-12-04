"""Read bounded visible card fields, without opening links or referenced text.

This is a deliberately narrow XML view, not a mini-program content reader.
Unknown card types can have readable titles but cannot authorize an automatic
reminder. Original XML remains local evidence in the normalizer's raw record.
"""
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class CardText:
    kind: str
    text: str
    parsed: bool


def parse_card(content):
    if not isinstance(content, str) or not content or len(content) > 20000:
        return None
    # Client group records may prepend a sender ID. Do not search arbitrary
    # prose for a nested XML fragment and mistake a quotation for a new card.
    xml = re.sub(r'\A[A-Za-z0-9_@.\-]{1,128}:\r?\n', '', content, count=1).strip()
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', xml, re.IGNORECASE):
        return None
    try:
        root = ET.fromstring(xml)
        if root.tag != 'msg' or len(root.findall('./appmsg')) != 1:
            return None
        app = root.find('./appmsg')
        fields = {}
        for name, limit, required in [('type', 4, True), ('title', 500, True), ('des', 2000, False)]:
            elements = app.findall('./' + name)
            if len(elements) > 1 or required and len(elements) != 1:
                return None
            element = elements[0] if elements else None
            if element is not None and len(element):
                return None
            value = (element.text or '').strip() if element is not None else ''
            if len(value) > limit or re.search(r'<[^>]+>', value):
                return None
            fields[name] = value
        kind = fields['type']
        if not re.fullmatch(r'[0-9]{1,4}', kind) or not fields['title']:
            return None
        parts = (fields['title'],) if kind == '57' else (fields['title'], fields['des'])
        visible = '\n'.join(dict.fromkeys(value for value in parts if value))
        supported = kind in ('5', '33', '36') and app.find('.//refermsg') is None
        return CardText(kind, visible, supported)
    except (ET.ParseError, ValueError):
        return None
