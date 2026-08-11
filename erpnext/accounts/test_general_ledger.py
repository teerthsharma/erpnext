import struct

import frappe

from erpnext.accounts.general_ledger import merge_similar_entries
from erpnext.tests.utils import ERPNextTestSuite

AMOUNT_FIELDS = [
	"debit",
	"debit_in_account_currency",
	"debit_in_transaction_currency",
	"credit",
	"credit_in_account_currency",
	"credit_in_transaction_currency",
]


def gl_row(row_id, account, debit=0.0, credit=0.0, skip_merge=False):
	"""A GL row carrying only the fields merge_similar_entries reads.

	`row_id` is not a GL Entry field. It rides along so a test can assert which
	object survived as the representative of its merge class.
	"""
	row = frappe._dict(
		{
			"row_id": row_id,
			"account": account,
			"cost_center": "_Test Cost Center",
			"party": "",
			"party_type": "",
			# deliberately not "Journal Entry": that is the one voucher type the
			# zero-amount filter looks up in the database, and these rows are
			# fixtures with no document behind them
			"voucher_type": "Sales Invoice",
			"voucher_no": "_TEST-SINV-0001",
			"voucher_detail_no": "",
			"against_voucher": "",
			"against_voucher_type": "",
			"project": "",
			"finance_book": "",
			"company": "_Test Company",
			"_skip_merge": skip_merge,
		}
	)
	for field in AMOUNT_FIELDS:
		row[field] = 0.0
	row.debit = debit
	row.debit_in_account_currency = debit
	row.credit = credit
	row.credit_in_account_currency = credit
	return row


class TestMergeSimilarEntries(ERPNextTestSuite):
	"""merge_similar_entries partitions gl_map by merge_key.

	The output is fixed by the input alone: rows appear in first-appearance
	order of their merge class, the first row of a class is the object the rest
	of the class accumulates into, and rows flagged _skip_merge pass through at
	their original position. These tests pin all three, because the obvious
	rewrites of the merge loop break them one at a time:

	* collecting into a dict and appending its values at the end moves every
	  merged row behind every skipped row
	* reassigning the representative on each hit keeps the last row of a class
	  instead of the first
	* sorting by merge_key before grouping reorders classes against the input

	`precision` is passed explicitly so the assertions do not depend on the
	GL Entry debit field's currency precision on the test site.
	"""

	def assert_amounts_exact(self, row, expected):
		"""Compare as IEEE-754 bit patterns, not with assertAlmostEqual."""
		for field, value in expected.items():
			self.assertEqual(
				struct.pack("<d", float(row.get(field) or 0)),
				struct.pack("<d", float(value)),
				msg=f"{field}: {row.get(field)!r} != {value!r}",
			)

	def test_merged_rows_keep_first_appearance_order_across_a_skipped_row(self):
		gl_map = [
			gl_row(1, "_Test Account A", debit=10.0),
			gl_row(2, "_Test Account S", debit=5.0, skip_merge=True),
			gl_row(3, "_Test Account B", debit=7.0),
			gl_row(4, "_Test Account A", debit=3.0),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1, 2, 3])
		self.assert_amounts_exact(merged[0], {"debit": 13.0})
		self.assert_amounts_exact(merged[1], {"debit": 5.0})
		self.assert_amounts_exact(merged[2], {"debit": 7.0})

	def test_first_row_of_a_class_is_the_representative(self):
		gl_map = [
			gl_row(1, "_Test Account A", debit=1.0),
			gl_row(2, "_Test Account A", debit=2.0),
			gl_row(3, "_Test Account A", debit=4.0),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1])
		self.assert_amounts_exact(merged[0], {"debit": 7.0, "debit_in_account_currency": 7.0, "credit": 0.0})

	def test_class_order_follows_the_input_not_the_merge_key(self):
		# "_Test Account Z" appears first, so it must come out first even though
		# it sorts after "_Test Account A".
		gl_map = [
			gl_row(1, "_Test Account Z", debit=1.0),
			gl_row(2, "_Test Account A", debit=2.0),
			gl_row(3, "_Test Account Z", debit=4.0),
			gl_row(4, "_Test Account A", debit=8.0),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1, 2])
		self.assert_amounts_exact(merged[0], {"debit": 5.0})
		self.assert_amounts_exact(merged[1], {"debit": 10.0})

	def test_skipped_rows_are_never_merged_into_each_other(self):
		gl_map = [gl_row(i, "_Test Account A", debit=float(i), skip_merge=True) for i in range(1, 5)]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1, 2, 3, 4])
		for row, expected in zip(merged, [1.0, 2.0, 3.0, 4.0], strict=True):
			self.assert_amounts_exact(row, {"debit": expected})

	def test_a_skipped_row_does_not_absorb_a_later_matching_row(self):
		# The skipped row is never given a merge_key, so the row that follows it
		# with identical merge properties must open its own class.
		gl_map = [
			gl_row(1, "_Test Account A", debit=10.0, skip_merge=True),
			gl_row(2, "_Test Account A", debit=3.0),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1, 2])
		self.assert_amounts_exact(merged[0], {"debit": 10.0})
		self.assert_amounts_exact(merged[1], {"debit": 3.0})

	def test_debit_and_credit_legs_of_one_class_accumulate_independently(self):
		gl_map = [
			gl_row(1, "_Test Account A", debit=10.0),
			gl_row(2, "_Test Account A", credit=4.0),
			gl_row(3, "_Test Account A", debit=2.5),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [1])
		self.assert_amounts_exact(
			merged[0],
			{
				"debit": 12.5,
				"debit_in_account_currency": 12.5,
				"credit": 4.0,
				"credit_in_account_currency": 4.0,
			},
		)

	def test_zero_amount_classes_are_dropped_after_merging(self):
		# The merge only ever adds, so a class is zero at the end exactly when
		# every row in it was zero. Both zero rows still have to merge first:
		# the filter runs on the merged list, not on the input.
		gl_map = [
			gl_row(1, "_Test Account A", debit=0.0),
			gl_row(2, "_Test Account A", debit=0.0),
			gl_row(3, "_Test Account B", debit=6.0),
		]

		merged = merge_similar_entries(gl_map, precision=2)

		self.assertEqual([row.row_id for row in merged], [3])
		self.assert_amounts_exact(merged[0], {"debit": 6.0})

	def test_amounts_below_precision_are_dropped(self):
		gl_map = [
			gl_row(1, "_Test Account A", debit=0.001),
			gl_row(2, "_Test Account A", debit=0.001),
			gl_row(3, "_Test Account B", debit=6.0),
		]

		# 0.002 rounds to 0.00 at precision 2, so the class is filtered out.
		merged = merge_similar_entries(gl_map, precision=2)
		self.assertEqual([row.row_id for row in merged], [3])

		# At precision 3 it survives, proving the filter and not the merge is
		# what dropped it above.
		merged = merge_similar_entries(
			[gl_row(1, "_Test Account A", debit=0.001), gl_row(2, "_Test Account A", debit=0.001)],
			precision=3,
		)
		self.assertEqual([row.row_id for row in merged], [1])
		self.assert_amounts_exact(merged[0], {"debit": 0.002})

	def test_empty_gl_map(self):
		self.assertEqual(merge_similar_entries([], precision=2), [])
