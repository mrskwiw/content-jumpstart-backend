"""Hook Uniqueness Validator

Detects duplicate or near-duplicate opening lines in posts.
Uses MinHash/LSH for O(n log n) performance on large post sets.
"""

import difflib
import re
from typing import Any, Dict, List, Optional

from ..config.constants import HOOK_SIMILARITY_THRESHOLD
from ..config.platform_specs import PLATFORM_HOOK_SPECS
from ..models.client_brief import Platform
from ..models.post import Post

# Optional: MinHash/LSH for performance optimization
try:
    from datasketch import MinHash, MinHashLSH  # type: ignore[import-untyped]

    MINHASH_AVAILABLE = True
except ImportError:
    MINHASH_AVAILABLE = False


_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
_NON_WORD = re.compile(r"[^\w\s]|_", re.UNICODE)
_ELLIPSIS_LEAD = re.compile(r"^(.+?)\s*(?:\u2026|\.{3})")

# A shared opening of this many normalised words is flagged on its own.
MIN_SHARED_PREFIX_WORDS = 3


def normalize_hook(text: str) -> str:
    """Normalise a hook for comparison (Bug #302).

    Lower-cases, replaces every number with ``#`` (so "3 minutes" and "2 minutes"
    compare equal), and strips punctuation, emoji and extra whitespace.

    Args:
        text: Raw hook text.

    Returns:
        Normalised, single-spaced string.
    """
    lowered = _DIGITS.sub(" # ", text.lower())
    return " ".join(_NON_WORD.sub(" ", lowered).split())


def hook_opener(text: str) -> str:
    """Return the lead-in clause of a hook that ends in an ellipsis, else "".

    "Everyone says... " -> "everyone says". Used to catch two posts that share a
    stock opener even though the rest of the hook differs.

    Args:
        text: Raw hook text.

    Returns:
        Normalised opener, or an empty string when the hook has no ellipsis lead-in.
    """
    match = _ELLIPSIS_LEAD.match(text.strip())
    return normalize_hook(match.group(1)) if match else ""


class HookValidator:
    """Validates hook uniqueness across a set of posts

    Uses MinHash/LSH for O(n log n) performance when available,
    falls back to O(n²) algorithm for small datasets or when library unavailable.
    """

    def __init__(
        self,
        similarity_threshold: Optional[float] = None,
        use_optimized: bool = True,
        minhash_threshold: int = 50,
    ):
        """
        Initialize hook validator

        Args:
            similarity_threshold: Similarity ratio above which hooks are considered duplicates (0.0-1.0)
                                  Defaults to HOOK_SIMILARITY_THRESHOLD from constants
            use_optimized: Use optimized MinHash/LSH algorithm when available (default: True)
            minhash_threshold: Minimum post count to use MinHash (below this uses simple algorithm)
        """
        self.similarity_threshold = similarity_threshold or HOOK_SIMILARITY_THRESHOLD
        self.use_optimized = use_optimized and MINHASH_AVAILABLE
        self.minhash_threshold = minhash_threshold

    def validate(self, posts: List[Post]) -> Dict[str, Any]:
        """
        Validate hook uniqueness and platform-specific hook length requirements

        Args:
            posts: List of Post objects to validate

        Returns:
            Dictionary with validation results:
            - passed: bool (True if both uniqueness AND length requirements pass)
            - duplicates: List of duplicate pairs
            - uniqueness_score: float (0.0-1.0)
            - hook_length_issues: List of platform-specific length violations
            - issues: List of all issue descriptions (uniqueness + length)
            - metric: Combined metric string
            - platform: Detected platform (or None)
        """
        # Detect platform for platform-specific validation
        platform = self._detect_platform(posts)

        # Validate hook uniqueness (existing logic)
        hooks = self._extract_hooks(posts)
        duplicates = self._find_duplicates(hooks, posts)

        # Calculate uniqueness score (percentage of unique hooks)
        total_pairs = len(posts) * (len(posts) - 1) / 2  # n choose 2
        duplicate_pairs = len(duplicates)
        uniqueness_score = 1.0 - (duplicate_pairs / total_pairs if total_pairs > 0 else 0)

        # Validate platform-specific hook lengths (new logic)
        hook_length_violations = self._validate_hook_lengths(posts, platform)

        # Build combined issues list
        issues = []

        # Add uniqueness issues
        for dup in duplicates:
            issues.append(
                f"Posts {dup['post1_idx']+1} and {dup['post2_idx']+1} have similar hooks "
                f"({dup['similarity']:.0%} similar)"
            )

        # Add hook length issues
        for violation in hook_length_violations:
            issues.append(f"Post {violation['post_idx']+1}: {violation['violation']}")

        # Build metric string
        unique_count = len(posts) - len(duplicates)
        length_pass_count = len(posts) - len(hook_length_violations)

        if platform:
            metric = (
                f"{unique_count}/{len(posts)} unique hooks, "
                f"{length_pass_count}/{len(posts)} meet {platform.value} hook length requirements"
            )
        else:
            metric = f"{unique_count}/{len(posts)} unique hooks"

        # Bug #136/#138: check for repeated narrative scaffolds in post body
        # (not just hooks) — e.g. "One patient told us last month" appearing 3×
        scaffold_matches = self._check_scaffold_patterns(posts)
        for match in scaffold_matches:
            issues.append(
                f"⚠ SCAFFOLD REPEAT: '{match['scaffold']}' used in "
                f"{match['count']} posts (indices {[p + 1 for p in match['post_indices']]}). "
                "Vary the patient/client story framing."
            )

        return {
            "passed": len(duplicates) == 0 and len(hook_length_violations) == 0,
            "duplicates": duplicates,
            "uniqueness_score": uniqueness_score,
            "hook_length_issues": hook_length_violations,
            "scaffold_matches": scaffold_matches,
            "issues": issues,
            "metric": metric,
            "platform": platform.value if platform else None,
        }

    def _detect_platform(self, posts: List[Post]) -> Optional[Platform]:
        """
        Detect platform from posts

        Args:
            posts: List of Post objects

        Returns:
            Platform enum if detected, None otherwise
        """
        if not posts:
            return None

        # Check first post's target_platform field
        first_post = posts[0]
        if hasattr(first_post, "target_platform") and first_post.target_platform:
            target = first_post.target_platform
            # Verify it's actually a Platform enum instance
            if isinstance(target, Platform):
                return target
            # If it's a string (edge case from mock or raw data), try to convert
            if isinstance(target, str):  # type: ignore[unreachable]
                try:
                    return Platform(target)
                except ValueError:
                    return None

        return None

    def _extract_hooks(self, posts: List[Post]) -> List[str]:
        """
        Extract first line (hook) from each post

        Args:
            posts: List of Post objects

        Returns:
            List of hook strings
        """
        hooks = []
        for post in posts:
            # Get first line, strip whitespace
            lines = post.content.strip().split("\n")
            hook = lines[0].strip() if lines else ""
            hooks.append(hook)

        return hooks

    def _validate_hook_lengths(
        self, posts: List[Post], platform: Optional[Platform]
    ) -> List[Dict[str, Any]]:
        """
        Validate hook lengths against platform-specific requirements

        Args:
            posts: List of Post objects
            platform: Platform enum (LinkedIn, Twitter, Facebook, Blog, Email)

        Returns:
            List of hook length violations with details
        """
        if not platform or platform not in PLATFORM_HOOK_SPECS:
            # Skip validation if platform not detected or not in specs
            return []

        hook_spec = PLATFORM_HOOK_SPECS[platform]
        violations = []

        for i, post in enumerate(posts):
            # Extract hook based on platform type
            if platform == Platform.BLOG:
                # Blog: First paragraph (up to double newline or 50 words)
                content = post.content.strip()
                paragraphs = content.split("\n\n")
                hook = paragraphs[0] if paragraphs else content
                hook_word_count = len(hook.split())
                max_words = hook_spec.get("hook_max_words", 50)

                if hook_word_count > max_words:
                    violations.append(
                        {
                            "post_idx": i,
                            "hook_length": hook_word_count,
                            "max_allowed": max_words,
                            "unit": "words",
                            "violation": f"Hook too long for {platform.value} ({hook_word_count} > {max_words} words)",
                        }
                    )
            else:
                # Social platforms: First line or entire post (whichever is shorter)
                lines = post.content.strip().split("\n")
                first_line = lines[0].strip() if lines else ""

                # For Twitter/Facebook, entire post might be shorter than first line
                # (if post is single line with no breaks)
                if platform in [Platform.TWITTER, Platform.FACEBOOK]:
                    # Use entire post if it's shorter than arbitrary "first line" split
                    hook = (
                        post.content.strip()
                        if len(post.content.strip()) < len(first_line) + 50
                        else first_line
                    )
                else:
                    hook = first_line

                hook_char_count = len(hook)
                max_chars = hook_spec.get("hook_max_chars", 140)

                if hook_char_count > max_chars:
                    violations.append(
                        {
                            "post_idx": i,
                            "hook_length": hook_char_count,
                            "max_allowed": max_chars,
                            "unit": "characters",
                            "violation": f"Hook too long for {platform.value} ({hook_char_count} > {max_chars} chars)",
                        }
                    )

        return violations

    def _find_duplicates(self, hooks: List[str], posts: List[Post]) -> List[Dict[str, Any]]:
        """
        Find duplicate or near-duplicate hooks

        Uses optimized MinHash/LSH algorithm for large datasets (O(n log n)),
        falls back to simple pairwise comparison for small datasets (O(n²)).

        Args:
            hooks: List of hook strings
            posts: List of Post objects (for indexing)

        Returns:
            List of duplicate pairs with similarity scores
        """
        # Use optimized algorithm for large datasets
        if self.use_optimized and len(hooks) >= self.minhash_threshold:
            return self._find_duplicates_optimized(hooks, posts)

        # Use simple algorithm for small datasets or when optimization unavailable
        return self._find_duplicates_simple(hooks, posts)

    def _find_duplicates_simple(self, hooks: List[str], posts: List[Post]) -> List[Dict[str, Any]]:
        """
        Simple O(n²) pairwise comparison algorithm

        Used for small datasets (< 50 posts) or when MinHash unavailable.

        Args:
            hooks: List of hook strings
            posts: List of Post objects (for indexing)

        Returns:
            List of duplicate pairs with similarity scores
        """
        duplicates = []

        for i in range(len(hooks)):
            for j in range(i + 1, len(hooks)):
                similarity = self._pair_similarity(hooks[i], hooks[j])

                if similarity >= self.similarity_threshold:
                    duplicates.append(
                        {
                            "post1_idx": i,
                            "post2_idx": j,
                            "hook1": hooks[i],
                            "hook2": hooks[j],
                            "similarity": similarity,
                            "post1_template": posts[i].template_name,
                            "post2_template": posts[j].template_name,
                        }
                    )

        return duplicates

    def _find_duplicates_optimized(
        self, hooks: List[str], posts: List[Post]
    ) -> List[Dict[str, Any]]:
        """
        Optimized O(n log n) duplicate detection using MinHash/LSH

        Uses Locality-Sensitive Hashing to find candidate pairs efficiently,
        then verifies with exact similarity calculation.

        Args:
            hooks: List of hook strings
            posts: List of Post objects (for indexing)

        Returns:
            List of duplicate pairs with similarity scores
        """
        if not MINHASH_AVAILABLE:
            # Fallback to simple algorithm
            return self._find_duplicates_simple(hooks, posts)

        # Initialize LSH index with similarity threshold
        # num_perm controls accuracy (higher = more accurate but slower)
        lsh = MinHashLSH(threshold=self.similarity_threshold, num_perm=128)
        minhashes = {}

        # Build MinHash index - O(n)
        for i, hook in enumerate(hooks):
            if not hook or not hook.strip():
                continue

            m = MinHash(num_perm=128)
            # Tokenize by words and add to MinHash
            words = normalize_hook(hook).split()
            for word in words:
                m.update(word.encode("utf-8"))

            key = f"hook_{i}"
            lsh.insert(key, m)
            minhashes[key] = m

        def opener_key(hook: str) -> str:
            words = normalize_hook(hook).split()
            return " ".join(words[:MIN_SHARED_PREFIX_WORDS])

        opener_buckets: Dict[str, List[int]] = {}
        for idx, hook in enumerate(hooks):
            if hook and hook.strip():
                opener_buckets.setdefault(opener_key(hook), []).append(idx)
        # Two-word ellipsis openers ("Everyone says...") get their own bucket key.
        for idx, hook in enumerate(hooks):
            lead = hook_opener(hook)
            if lead and len(lead.split()) < MIN_SHARED_PREFIX_WORDS:
                opener_buckets.setdefault(lead, []).append(idx)

        # Query for duplicates - O(n log n) average case
        duplicates = []
        seen_pairs = set()

        for i, hook in enumerate(hooks):
            if not hook or not hook.strip():
                continue

            key = f"hook_{i}"
            if key not in minhashes:
                continue

            # Find candidate matches using LSH
            candidates = set(lsh.query(minhashes[key]))
            # Shared openers are invisible to the Jaccard-based LSH: add every hook
            # that starts with the same first words as extra candidates (O(n) buckets).
            for bucket_key in (opener_key(hook), hook_opener(hook)):
                candidates |= {f"hook_{j}" for j in opener_buckets.get(bucket_key, [])}

            for candidate_key in candidates:
                j = int(candidate_key.split("_")[1])

                # Skip self-matches and already-seen pairs
                if i >= j or (i, j) in seen_pairs:
                    continue

                # Verify with exact similarity calculation
                similarity = self._pair_similarity(hooks[i], hooks[j])

                if similarity >= self.similarity_threshold:
                    duplicates.append(
                        {
                            "post1_idx": i,
                            "post2_idx": j,
                            "hook1": hooks[i],
                            "hook2": hooks[j],
                            "similarity": similarity,
                            "post1_template": posts[i].template_name,
                            "post2_template": posts[j].template_name,
                        }
                    )
                    seen_pairs.add((i, j))

        return duplicates

    # Known repetitive narrative scaffolds: (compiled_pattern, friendly_name)
    _SCAFFOLD_PATTERNS: "List[tuple]" = [
        (
            re.compile(
                r"one.{0,15}patient.{0,15}told.{0,20}(last month|this month|recently|last week)",
                re.IGNORECASE,
            ),
            "patient-anecdote scaffold",
        ),
        (
            re.compile(
                r"a patient.{0,10}(mentioned|shared|said).{0,20}(last month|this month|recently)",
                re.IGNORECASE,
            ),
            "patient-anecdote scaffold",
        ),
        (
            re.compile(
                r"i (recently|just) (had|spoke with|talked to) a (patient|client)", re.IGNORECASE
            ),
            "first-person patient intro",
        ),
        # GEN-07: cross-industry scaffolds that recur across a package's bodies.
        (
            re.compile(r"fax\s*machine", re.IGNORECASE),
            "fax-machine analogy",
        ),
        (
            re.compile(r"monday\s+mornings?", re.IGNORECASE),
            "Monday-morning testimonial",
        ),
        (
            re.compile(
                r"\$\s?\d+\s?[km]\b.{0,40}(sitting|stuck|waiting|inbox)",
                re.IGNORECASE,
            ),
            "dollar-figure stuck-in-inbox anecdote",
        ),
    ]

    def _check_scaffold_patterns(self, posts: List[Post]) -> List[Dict[str, Any]]:
        """Detect repeated narrative scaffolds anywhere in post bodies (GEN-07).

        The hook dedup checks only opening lines. Scaffold phrases like
        'One patient told us last month', a 'fax machine' analogy, a
        'Monday morning' testimonial, or a '$50K ... stuck in inbox' anecdote
        appear in the body and pass undetected when reused across a package.

        Scans the FULL post content (GEN-07 removed the earlier 400-char cap so
        mid/late-body scaffolds are caught); a scaffold is flagged only when it
        recurs in >= 2 posts, which keeps single legitimate uses from tripping it.
        """
        results: List[Dict[str, Any]] = []
        for pattern, scaffold_name in self._SCAFFOLD_PATTERNS:
            matching = [i for i, post in enumerate(posts) if pattern.search(post.content)]
            if len(matching) >= 2:
                results.append(
                    {
                        "scaffold": scaffold_name,
                        "post_indices": matching,
                        "count": len(matching),
                    }
                )
        return results

    def _calculate_similarity(self, text1: str, text2: str) -> float:
        """
        Calculate similarity between two hooks.

        Hooks are normalised first (numbers collapsed, punctuation stripped) so
        a hook that differs only in a figure scores as the near-duplicate it is.
        Shared openers are handled by _pair_similarity.

        Args:
            text1: First text string
            text2: Second text string

        Returns:
            Similarity ratio (0.0-1.0)
        """
        n1, n2 = normalize_hook(text1), normalize_hook(text2)
        if not n1 or not n2:
            return 0.0
        return difflib.SequenceMatcher(None, n1, n2).ratio()

    def _pair_similarity(self, text1: str, text2: str) -> float:
        """Similarity used to decide duplicates: ratio, or 1.0 for a shared opener."""
        if self._shares_opener(text1, text2, normalize_hook(text1), normalize_hook(text2)):
            return 1.0
        return self._calculate_similarity(text1, text2)

    @staticmethod
    def _shares_opener(text1: str, text2: str, n1: str, n2: str) -> bool:
        """True when two hooks open identically (see _calculate_similarity)."""
        w1, w2 = n1.split(), n2.split()
        prefix = 0
        for a, b in zip(w1, w2):
            if a != b:
                break
            prefix += 1
        if prefix >= MIN_SHARED_PREFIX_WORDS:
            return True
        o1, o2 = hook_opener(text1), hook_opener(text2)
        return bool(o1) and o1 == o2 and len(o1.split()) >= 2
