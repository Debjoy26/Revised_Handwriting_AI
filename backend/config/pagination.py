import os

from rest_framework.pagination import PageNumberPagination


class DocumentPagination(PageNumberPagination):
    page_size = int(os.environ.get("NBAI_PAGE_SIZE", "25") or 25)
    page_size_query_param = None  # fixed server page size so clients can't force huge pages
    max_page_size = 50
