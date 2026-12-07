"""Check the opt-in staging settings in both Admiral configuration formats."""
import unittest

from configuration import SERVICE, compose, configuration


class ConfigurationTests(unittest.TestCase):
    image = 'ghcr.io/example/arm@sha256:' + 'a' * 64

    def test_default_profile(self):
        config = configuration(self.image)
        document = compose(config)
        self.assertNotIn('secrets', config['spec']['services'][SERVICE])
        self.assertNotIn('secrets', document['services'][SERVICE]['x-admrl'])
        self.assertNotIn('options', config['spec'])
        self.assertNotIn('options', document['x-admrl'])

    def test_single_service_profile(self):
        config = configuration(self.image, single_service_compat=True)
        document = compose(config)
        self.assertEqual(config['spec']['services'][SERVICE]['secrets'], ['*'])
        self.assertEqual(document['services'][SERVICE]['x-admrl']['secrets'], 'all')
        self.assertEqual(config['spec']['options'], {'isolateDevices': True})
        self.assertEqual(document['x-admrl']['options'], config['spec']['options'])
