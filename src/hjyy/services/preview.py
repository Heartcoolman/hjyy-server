"""TW 63.1.1.79 character menu. See M1 §2.1. Model IDs are not RPC fields."""
import json
from types import MappingProxyType

from hjyy.config import ROOT


def load_models(path):
    return parse_models(json.loads(path.read_text(encoding='utf8')))


def parse_models(source):
    if source['build'] != '63.1.1.79':
        raise ValueError('Unexpected character data version')
    models = {}
    for row in source['schools']:
        school = row['school']
        if type(school) is not int or school < 1 or school in models or not row['bodytype']:
            raise ValueError('Invalid school')
        mapping = {}
        for body, model in zip(row['bodytype'], row['model_id_login'], strict=True):
            if type(body) is not int or body not in range(4) or body in mapping:
                raise ValueError('Invalid body type')
            if type(model) is not int or model <= 0:
                raise ValueError('Invalid login model')
            mapping[body] = model
        models[school] = MappingProxyType(mapping)
    if not models:
        raise ValueError('Missing school models')
    return MappingProxyType(models)


MODELS = load_models(ROOT / 'data/tw_school_models.json')


def body_type(school, fields, models=MODELS):
    if type(school) is not int or school not in models:
        raise ValueError('Unknown school')
    variants = models[school]
    # A local default for incomplete simulator inputs, preserving the source order.
    body = fields.get('body_type', next(iter(variants)))
    if type(body) is not int or body not in variants:
        raise ValueError('Unsupported school/body combination')
    return body
