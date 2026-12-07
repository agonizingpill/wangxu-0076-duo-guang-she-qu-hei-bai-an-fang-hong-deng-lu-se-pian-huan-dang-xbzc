"""Dispatch principal-component photometer modeling."""
from core.errors import DomainError
from domain.filter_calibration import model


def run(conn,kind,payload):
    if kind!="model_darkroom_fog":
        raise DomainError(422,"Unknown darkroom photometry task")
    return model(conn,payload["trial"],payload["meter"])
