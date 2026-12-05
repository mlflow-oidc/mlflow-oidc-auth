#!/usr/bin/env bash
export MLFLOW_OIDC_AUTH_VERSION=${1:-0.0.0.dev0}
pushd web-react &&\
yarn install &&\
yarn release &&\
popd &&\
rm -rf dist build mlflow_oidc_auth.egg-info &&\
python -m build &&\
python scripts/ci/check_wheel_contents.py --require-ui dist/*.whl
