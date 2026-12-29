"""Only these explicitly reviewed releases may serve a work order."""

from pull05.packages import Catalog


CATALOG = Catalog(
    name="book-translation",
    default="1.0.0",
    legacy="1.0.0",
    approved={"1.0.0": "dca856a9ad15cb8413dc092f13eea2dccf01a52aa5917a2c846dd07c8237a8ab"},
)
