import unittest

from avito_worker.contacts import extract_contacts


class ContactExtractionTests(unittest.TestCase):
    def test_extracts_telegram_username_and_russian_phone(self):
        self.assertEqual(
            extract_contacts("Мой Telegram @maria_smith, номер +7 (999) 123-45-67"),
            [("username", "@maria_smith"), ("phone", "+7 (999) 123-45-67")],
        )

    def test_extracts_labeled_username_and_unformatted_russian_phone(self):
        self.assertEqual(
            extract_contacts("Telegram: alexander_7, мой телефон 89991234567"),
            [("username", "@alexander_7"), ("phone", "89991234567")],
        )

    def test_extracts_telegram_link_and_international_phone(self):
        self.assertEqual(
            extract_contacts("Связь: https://t.me/hello_friend, +421 910 123 456"),
            [("username", "@hello_friend"), ("phone", "+421 910 123 456")],
        )

    def test_deduplicates_same_handle_and_phone(self):
        self.assertEqual(
            extract_contacts("@maria_smith или t.me/maria_smith; +7 999 123-45-67 "
                             "и 7 (999) 123 45 67"),
            [("username", "@maria_smith"), ("phone", "+7 999 123-45-67")],
        )

    def test_ignores_dates_prices_short_numbers_and_email_user(self):
        self.assertEqual(
            extract_contacts("Дата 02.12.2026, цена 1000 ₽, код 12345678, a@domain.com"),
            [],
        )


if __name__ == "__main__":
    unittest.main()
