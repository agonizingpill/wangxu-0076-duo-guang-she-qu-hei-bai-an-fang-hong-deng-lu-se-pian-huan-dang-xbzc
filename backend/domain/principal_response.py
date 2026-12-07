"""Estimate black-and-white paper fog with principal component regression."""
from hashlib import sha256
import json

import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from core.errors import DomainError


def fingerprint(rows):
    return sha256(json.dumps(rows,sort_keys=True,default=str).encode()).hexdigest()


def doses(row):
    return [float(row[name]*row["minutes"]) for name in ("blue","green","red")]


def assess(history,reported):
    if len(history) < 24:
        raise DomainError(409,"Photometric calibration requires 24 prior checks in the same paper class")
    x=np.asarray([doses(row) for row in history])
    point=np.asarray(doses(reported))
    if np.any(point<x.min(axis=0)) or np.any(point>x.max(axis=0)):
        raise DomainError(409,"Integrated lamp readings exceed this paper class's calibration range")
    scale=StandardScaler().fit(x)
    standardized=scale.transform(x)
    if np.linalg.matrix_rank(standardized)<2:
        raise DomainError(409,"Calibration must vary in at least two independent light directions")
    reduction=PCA(n_components=2,svd_solver="full").fit(standardized)
    learned=reduction.transform(standardized)
    target=np.asarray([row["measured_fog"] for row in history],dtype=float)
    fit=Ridge(alpha=.25).fit(learned,target)
    expected=max(0.0,float(fit.predict(reduction.transform(scale.transform([point])))[0]))
    rmse=float(np.sqrt(np.mean((fit.predict(learned)-target)**2)))
    return {"method":"principal_component_regression","sample_count":len(history),"training_sha256":fingerprint(history),
            "explained_variance_ratio":reduction.explained_variance_ratio_.round(7).tolist(),"training_rmse":round(rmse,7),
            "predicted_fog":round(expected,6),"finding":"ready" if expected+rmse<=.05 else "hold"}
