from math import exp, pi
from unittest import TestCase

from gex.history import Observation
from gex.probability import Law, cdf, law, price_bands, signal, walls


def example():
    return Observation("SPY", 100, 100, 100, 23500, 100., .2, "2026-12-11", .02,
                       {"2026-12-11": [(98., -5.), (100., 10.), (102., 8.)]}, {"2026-12-11": .2})


class ProbabilityTests(TestCase):
    def test_close_mass_and_adaptive_bands(self):
        obs = example()
        model = law(obs)
        for p in (.68, .95):
            self.assertAlmostEqual(model.band(*model.central(p)), p)
        for step in ("auto", ".5", "1", "2.5", "5", "10", "strike"):
            bands = price_bands(obs, step)
            self.assertAlmostEqual(sum(model.band(a,b) for a,b,_ in bands)
                                   + model.below(bands[0][0]) + 1 - model.below(bands[-1][1]), 1.)
        self.assertEqual(walls(obs), (98,102))
        self.assertGreater(signal(obs), 0)

    def test_reflection_and_independent_spectral_solution(self):
        for spread in (.001, .01, .1):
            model = Law(100, 0, spread)
            for n in (.1, .5, 1., 2., 5., 10.):
                lo, hi = 100 * exp(-spread * n), 100 * exp(spread * n)
                self.assertAlmostEqual(model.touch(hi), 2 * cdf(-n))
                self.assertAlmostEqual(model.touch(hi), model.touch(lo))
                survival = 4/pi * sum((-1)**k / (2*k+1) * exp(-((2*k+1)*pi)**2 / (8*n*n)) for k in range(100))
                self.assertAlmostEqual(model.stay(lo, hi), survival)

    def test_drift_and_bounds(self):
        for drift in (-.003, -.0001, 0, .0001, .003):
            for spread in (.0003, .01, .2):
                model = Law(100, drift, spread)
                self.assertEqual(model.touch(100), 1)
                self.assertEqual(model.stay(100, 103), 0)
                self.assertAlmostEqual(model.stay(.01, 101), 1 - model.touch(101))
                self.assertAlmostEqual(model.stay(99, 100000), 1 - model.touch(99))
                last = 0
                for distance in (.01, .1, 1., 2., 5., 20.):
                    lo, hi = 100-distance, 100+distance
                    stay = model.stay(lo, hi)
                    self.assertGreaterEqual(stay + 1e-10, last)
                    self.assertLessEqual(stay, model.band(lo, hi) + 1e-10)
                    self.assertGreaterEqual(stay + 1e-10, 1-model.touch(lo)-model.touch(hi))
                    last = stay
