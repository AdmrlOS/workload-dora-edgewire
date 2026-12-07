#!/usr/bin/env python3
"""Render the Dora workload as an Admiral creation body or a Compose document."""
import argparse
import json
import re


NAME = 'Dora Arm - EdgeWire Replay'
SERVICE = 'app'
VOLUME = 'arm-data'
EDGEWIRE = {'services': [
    {'name': 'arm', 'protocol': 'tcp', 'port': 8080, 'service': SERVICE},
    {'name': 'arm-realtime', 'protocol': 'udp', 'port': 8081, 'service': SERVICE},
    {'name': 'foxglove', 'protocol': 'tcp', 'port': 8765, 'service': SERVICE},
]}


def configuration(image, registry_credential=None, *, single_service_compat=False):
    if not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', image):
        raise ValueError('use your published registry/repository@sha256:<64 lowercase hex>')
    service = {
        'image': image,
        # The entrypoint prepares /data, changes to /opt/demo and drops privileges.
        'processDefaults': 'root',
        'environment': {'PORT': '8080'},
        'volumes': [{'name': VOLUME, 'destination': '/data'}],
    }
    if registry_credential:
        service['registryCredentialId'] = registry_credential
    spec = {'services': {SERVICE: service}, 'desiredState': 'RUNNING',
            'volumes': {VOLUME: {'options': ['rbind', 'rw']}}, 'edgewire': EDGEWIRE}
    if single_service_compat:
        service['secrets'] = ['*']
        spec['options'] = {'isolateDevices': True}
    return {
        'name': NAME,
        'description': 'Drive the Dora arm and replay recorded motion in Foxglove over Admiral EdgeWire.',
        'tags': ['dora', 'edgewire', 'foxglove', 'simulation'],
        'spec': spec,
    }


def compose(config):
    spec = config['spec']
    service = spec['services'][SERVICE]
    app = {'image': service['image'], 'environment': service['environment'],
           'restart': 'always', 'volumes': [VOLUME + ':/data']}
    app['x-admrl'] = {key: service[key] for key in ('processDefaults', 'registryCredentialId')
                      if key in service}
    admiral = {'version': 1, 'edgewire': spec['edgewire']}
    if service.get('secrets') == ['*']:
        app['x-admrl']['secrets'] = 'all'
    if 'options' in spec:
        admiral['options'] = spec['options']
    return {'name': 'dora-edgewire-arm-replay',
            'x-admrl': admiral,
            'services': {SERVICE: app}, 'volumes': {VOLUME: {'x-admrl': spec['volumes'][VOLUME]}}}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--registry-credential', help='Admiral credential ID for a private registry')
    parser.add_argument('--compose', action='store_true', help='Emit JSON accepted by admrl apply --compose')
    parser.add_argument('--single-service-compat', action='store_true',
                        help='Use the staging Orin single-service profile, including all attached secret files')
    args = parser.parse_args()
    config = configuration(args.image, args.registry_credential, single_service_compat=args.single_service_compat)
    print(json.dumps(compose(config) if args.compose else config, indent=2))
