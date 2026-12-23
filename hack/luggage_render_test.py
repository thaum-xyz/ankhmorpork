"""Tests for hack/luggage-render.py. Run with `make luggage-test`."""

import importlib.util
import json
import pathlib
import tempfile
import unittest

_spec = importlib.util.spec_from_file_location(
    "luggage_render", pathlib.Path(__file__).with_name("luggage-render.py")
)
lr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lr)

PULLER = "docker.io/library/busybox:1.38.0"


def deploy(ns, name, images, owner_label="kustomize.toolkit.fluxcd.io/namespace", init=()):
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ns, "labels": {owner_label: ns}},
        "spec": {
            "template": {
                "spec": {
                    "containers": [{"name": f"c{i}", "image": img} for i, img in enumerate(images)],
                    "initContainers": [{"name": f"i{i}", "image": img} for i, img in enumerate(init)],
                }
            }
        },
    }


class ImagesByNamespace(unittest.TestCase):
    def test_groups_by_owning_flux_namespace_not_object_namespace(self):
        obj = deploy("platform-observability", "x", ["a:1"])
        obj["metadata"]["labels"] = {"kustomize.toolkit.fluxcd.io/namespace": "crds-owner"}
        self.assertEqual(lr.images_by_namespace([obj]), {"crds-owner": {"a:1"}})

    def test_helm_output_counts_for_the_helmrelease_namespace(self):
        obj = deploy("pocket-id", "p", ["ghcr.io/pocket-id/pocket-id:v2"], "helm.toolkit.fluxcd.io/namespace")
        self.assertEqual(lr.images_by_namespace([obj]), {"pocket-id": {"ghcr.io/pocket-id/pocket-id:v2"}})

    def test_init_containers_cronjobs_and_pods(self):
        cron = {
            "kind": "CronJob",
            "metadata": {"labels": {"kustomize.toolkit.fluxcd.io/namespace": "n"}},
            "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": "cron:1"}]}}}}},
        }
        pod = {
            "kind": "Pod",
            "metadata": {"labels": {"kustomize.toolkit.fluxcd.io/namespace": "n"}},
            "spec": {"containers": [{"image": "pod:1"}]},
        }
        objs = [deploy("n", "d", ["app:1"], init=["init:1"]), cron, pod]
        self.assertEqual(lr.images_by_namespace(objs), {"n": {"app:1", "init:1", "cron:1", "pod:1"}})

    def test_ignores_luggage_own_output_and_unowned_objects(self):
        own = deploy("n", "j", ["puller:1"])
        own["metadata"]["labels"]["kustomize.toolkit.fluxcd.io/name"] = "n-luggage"
        unowned = deploy("n", "u", ["stray:1"])
        unowned["metadata"]["labels"] = {}
        configmap = {"kind": "ConfigMap", "metadata": {"labels": {"kustomize.toolkit.fluxcd.io/namespace": "n"}}}
        self.assertEqual(lr.images_by_namespace([own, unowned, configmap]), {})


class PullJob(unittest.TestCase):
    def test_name_is_stable_hash_of_the_list(self):
        a = lr.pull_job("karakeep", ["b:1", "a:1"], PULLER)
        b = lr.pull_job("karakeep", ["a:1", "b:1"], PULLER)
        self.assertEqual(a, b)
        self.assertRegex(a["metadata"]["name"], r"^luggage-[0-9a-f]{8}$")
        self.assertNotEqual(a["metadata"]["name"], lr.pull_job("karakeep", ["a:2", "b:1"], PULLER)["metadata"]["name"])

    def test_one_image_volume_per_image_and_fail_open_limits(self):
        job = lr.pull_job("karakeep", ["b:1", "a:1"], PULLER)
        spec = job["spec"]
        pod = spec["template"]["spec"]
        self.assertEqual(
            [v["image"] for v in pod["volumes"]],
            [{"reference": "a:1", "pullPolicy": "IfNotPresent"}, {"reference": "b:1", "pullPolicy": "IfNotPresent"}],
        )
        self.assertEqual(len(pod["containers"][0]["volumeMounts"]), 2)
        self.assertEqual((spec["completions"], spec["parallelism"]), (2, 2))
        self.assertEqual(spec["activeDeadlineSeconds"], 1200)
        self.assertNotIn("ttlSecondsAfterFinished", spec)
        term = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][0]
        self.assertEqual(term["topologyKey"], "kubernetes.io/hostname")
        self.assertEqual(term["labelSelector"]["matchLabels"], {"batch.kubernetes.io/job-name": job["metadata"]["name"]})
        self.assertNotIn("cpu", pod["containers"][0]["resources"]["limits"])

    def test_images_txt_is_sorted_one_per_line(self):
        self.assertEqual(lr.images_txt({"b:1", "a:1"}), "a:1\nb:1\n")


class Stage(unittest.TestCase):
    def test_writes_only_opted_in_namespaces_and_keeps_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = pathlib.Path(tmp, "repo"), pathlib.Path(tmp, "out")
            (repo / "k8s/namespaces/karakeep/luggage/pull").mkdir(parents=True)
            (repo / "k8s/namespaces/karakeep/luggage/pull/.gitkeep").touch()
            (repo / "k8s/namespaces/atuin").mkdir(parents=True)
            (repo / "docs").mkdir()
            (repo / "docs/x.md").write_text("no")
            self.assertEqual(lr.opted_in(repo), ["karakeep"])
            lr.copy_allowed(repo, out)
            written = lr.write_luggage(out, {"karakeep": {"a:1"}, "atuin": {"b:1"}}, ["karakeep"], PULLER)
            self.assertEqual(written, ["karakeep"])
            self.assertFalse((out / "docs").exists())
            self.assertEqual((out / "k8s/namespaces/karakeep/images.txt").read_text(), "a:1\n")
            job = json.loads((out / "k8s/namespaces/karakeep/luggage/pull/job.yaml").read_text())
            self.assertEqual(job["metadata"]["namespace"], "karakeep")
            self.assertFalse((out / "k8s/namespaces/atuin/images.txt").exists())

    def test_namespace_with_no_images_gets_no_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            (out / "k8s/namespaces/n/luggage/pull").mkdir(parents=True)
            self.assertEqual(lr.write_luggage(out, {}, ["n"], PULLER), [])
            self.assertFalse((out / "k8s/namespaces/n/luggage/pull/job.yaml").exists())


if __name__ == "__main__":
    unittest.main()
