from django.urls import path
from wholesaleApp.views.master_config import master_configuration, product_attribute_create, product_attribute_toggle

urlpatterns = [
    path("master/configuration/", master_configuration, name="master_configuration"),
    path("master/attributes/create/", product_attribute_create, name="product_attribute_create"),
    path("master/attributes/<int:pk>/toggle/", product_attribute_toggle, name="product_attribute_toggle"),
]
