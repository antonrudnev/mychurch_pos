from django.urls import path

from .views import (
    ItemTypeSelectView,
    IncomingDocumentView,
    IncomingDocumentsView,
    IncomingTransactionDetailView,
    NewOpenListItemView,
    NewProductTransactionView,
    ProductGroupSelectView,
    ProductSearchView,
    TransactionCreateView,
    TransactionHomeView,
    TransactionListView,
    TransactionManageView,
    UnverifiedTransactionReviewView,
)

app_name = 'transactions'

urlpatterns = [
    path('', TransactionHomeView.as_view(), name='home'),
    path('incoming/', IncomingDocumentsView.as_view(), name='incoming_documents'),
    path(
        'incoming/<int:document_id>/',
        IncomingDocumentView.as_view(),
        name='incoming_document',
    ),
    path(
        'incoming/row/<int:pk>/',
        IncomingTransactionDetailView.as_view(),
        name='incoming_transaction_detail',
    ),
    path('mine/', TransactionListView.as_view(), name='transaction_list'),
    path(
        'review/',
        UnverifiedTransactionReviewView.as_view(),
        name='unverified_review',
    ),
    path(
        'mine/<int:transaction_id>/',
        TransactionManageView.as_view(),
        name='transaction_manage',
    ),
    path('types/', ItemTypeSelectView.as_view(), name='item_type_select'),
    path('types/products/', ProductGroupSelectView.as_view(), name='product_group_select'),
    path(
        'types/products/search/',
        ProductSearchView.as_view(),
        name='product_search',
    ),
    path(
        'types/<int:item_type_id>/new-item/',
        NewOpenListItemView.as_view(),
        name='new_open_list_item',
    ),
    path(
        'types/products/new/',
        NewProductTransactionView.as_view(),
        name='new_product_transaction',
    ),
    path(
        'types/<int:item_type_id>/new/',
        TransactionCreateView.as_view(),
        name='transaction_create',
    ),
]
