"""Go to Class / File / Symbol match names as IDEA does (CamelHumps): the user's "RMana" case and others."""
import unittest

from nspace.code.camel import filter_names, match, path_rank

NAMES = ["BaseItClusterManagementTest", "ClusterManagementApi", "ClusterManagementGroupManager", "RaftManager",
         "RaftGroupManager", "TimerManager", "ReplicaManager", "NullPointerException", "HTTPServer", "clusterManager",
         "PlacementDriverManager", "SingleOccurrenceClusterManagementConsumer"]


class CamelTest(unittest.TestCase):
    def test_capitals_go_to_word_starts(self):
        # "RMana" found cluste[rMana]gement: R must start a word, Mana the next one
        got = filter_names("RMana", NAMES)
        self.assertEqual(set(got), {"RaftManager", "RaftGroupManager", "ReplicaManager"})
        self.assertEqual(filter_names("CMGM", NAMES), ["ClusterManagementGroupManager"])
        self.assertEqual(filter_names("NPE", NAMES), ["NullPointerException"])
        self.assertEqual(filter_names("nPE", NAMES), ["NullPointerException"])
        self.assertIn("HTTPServer", filter_names("HS", NAMES))

    def test_lowercase_continues_or_starts_a_word(self):
        self.assertIn("ClusterManagementApi", filter_names("clMan", NAMES))
        self.assertIn("ClusterManagementApi", filter_names("cluman", NAMES))
        self.assertIsNone(match("anage", "ClusterManagementApi"))            # not inside a word, as IDEA
        self.assertIsNotNone(match("*anage", "ClusterManagementApi"))        # unless * says so

    def test_ranking(self):
        got = filter_names("Manager", NAMES + ["Manager"])
        self.assertEqual(got[0], "Manager")                                   # the whole name
        self.assertLess(got.index("RaftManager"), got.index("ClusterManagementGroupManager"))   # shorter first
        self.assertEqual(filter_names("Raft", NAMES)[0], "RaftManager")      # the name's start

    def test_files(self):
        self.assertIsNotNone(path_rank("RMana", "modules/raft/src/RaftManager.java"))
        self.assertIsNone(path_rank("RMana", "modules/x/ClusterManagementApi.java"))
        self.assertIsNotNone(path_rank("raft/RMana", "modules/raft/src/RaftManager.java"))
        self.assertIsNone(path_rank("table/RMana", "modules/raft/src/RaftManager.java"))
        self.assertIsNotNone(path_rank("RM.java", "a/RaftManager.java"))


class FileMaskTest(unittest.TestCase):
    def test_mask(self):
        from nspace.code.search import file_mask
        f = file_mask("*.java, !*Test.java")
        self.assertTrue(f("a/B.java"))
        self.assertFalse(f("a/BTest.java"))
        self.assertFalse(f("a/x.kt"))
        g = file_mask("src/**")
        self.assertTrue(g("m/src/a/b.py"))
        self.assertFalse(g("lib/a.py"))
        self.assertIsNone(file_mask("  "))
