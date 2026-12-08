<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div class="card budget-card">
        <label class="budget-label" for="budget-slider">{{ t('restocking.budget') }}</label>
        <div class="budget-row">
          <input
            id="budget-slider"
            type="range"
            min="0"
            :max="maxBudget"
            step="1000"
            v-model.number="budget"
            class="budget-slider"
          />
          <span class="budget-value">{{ formatMoney(budget) }}</span>
        </div>
      </div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.budget') }}</div>
          <div class="stat-value">{{ formatMoney(budget) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.plannedSpend') }}</div>
          <div class="stat-value">{{ formatMoney(plannedSpend) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remaining') }}</div>
          <div class="stat-value">{{ formatMoney(remaining) }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.selectedItems') }}</div>
          <div class="stat-value">{{ selectedSkus.length }}</div>
        </div>
      </div>

      <div v-if="orderResult" class="banner banner-success">
        <span>{{ t('restocking.orderPlaced', { orderNumber: orderResult.order_number, days: orderResult.lead_time_days }) }}</span>
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="banner banner-error">
        {{ t('restocking.orderFailed', { message: orderError }) }}
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3 class="card-title">{{ t('restocking.recommendations') }}</h3>
            <p class="hint">{{ t('restocking.recommendationHint') }}</p>
          </div>
          <div class="order-actions">
            <span v-if="selectedSkus.length === 0" class="hint">{{ t('restocking.noItemsSelected') }}</span>
            <button
              type="button"
              class="place-order-btn"
              :disabled="selectedSkus.length === 0 || submitting"
              @click="placeOrder"
            >
              {{ submitting ? t('restocking.placingOrder') : t('restocking.placeOrder') }}
            </button>
          </div>
        </div>
        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.select') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th>{{ t('restocking.table.quantity') }}</th>
                <th>{{ t('restocking.table.unitCost') }}</th>
                <th>{{ t('restocking.table.lineTotal') }}</th>
                <th>{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in ranked" :key="row.item_sku" :class="{ 'row-selected': isSelected(row.item_sku) }">
                <td>
                  <input
                    type="checkbox"
                    :checked="isSelected(row.item_sku)"
                    :disabled="isDisabled(row)"
                    :title="isDisabled(row) ? t('restocking.exceedsBudget') : ''"
                    @change="toggle(row.item_sku)"
                  />
                </td>
                <td><strong>{{ row.item_sku }}</strong></td>
                <td>
                  {{ row.item_name }}
                  <span v-if="recommendedSet.has(row.item_sku)" class="badge success recommended-tag">
                    {{ t('restocking.recommended') }}
                  </span>
                </td>
                <td>
                  <span :class="['badge', row.trend]">{{ t(`trends.${row.trend}`) }}</span>
                </td>
                <td>{{ row.forecasted_demand }}</td>
                <td>{{ formatMoneyDecimals(row.unit_cost) }}</td>
                <td><strong>{{ formatMoney(row.lineCost) }}</strong></td>
                <td>{{ t('restocking.days', { count: row.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

// Trend priority used for ranking: lower number = restocked first
const TREND_ORDER = { increasing: 0, stable: 1, decreasing: 2 }

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency } = useI18n()
    const loading = ref(true)
    const error = ref(null)
    const forecasts = ref([])

    const budget = ref(50000)
    const selectedSkus = ref([])
    const submitting = ref(false)
    const orderResult = ref(null)
    const orderError = ref(null)

    // Amounts are USD internally; only format for display
    const formatMoney = (amount) => formatCurrency(amount, currentCurrency.value)
    const formatMoneyDecimals = (amount) => formatCurrencyWithDecimals(amount, currentCurrency.value, 2)

    // Line cost = 30-day supply (forecasted_demand units) * unit cost
    const lineCost = (f) => f.forecasted_demand * f.unit_cost

    // Slider max: cost of restocking everything, rounded UP to the next 10,000
    const maxBudget = computed(() => {
      const total = forecasts.value.reduce((sum, f) => sum + lineCost(f), 0)
      return Math.max(10000, Math.ceil(total / 10000) * 10000)
    })

    /**
     * Ranking + greedy fill:
     * 1. Sort by trend (increasing -> stable -> decreasing); within a trend, by
     *    growth % ((forecasted - current) / current) descending.
     * 2. Walk the ranked list; an item is recommended if its line cost fits in
     *    the remaining budget (which is then reduced). Items that do not fit are
     *    skipped, but the walk continues so cheaper items further down can fit.
     */
    const recommendations = computed(() => {
      const growth = (f) => (f.current_demand > 0 ? (f.forecasted_demand - f.current_demand) / f.current_demand : 0)
      const sorted = [...forecasts.value].sort((a, b) => {
        const byTrend = (TREND_ORDER[a.trend] ?? 3) - (TREND_ORDER[b.trend] ?? 3)
        return byTrend !== 0 ? byTrend : growth(b) - growth(a)
      })

      let left = budget.value
      const rows = sorted.map((f) => {
        const cost = lineCost(f)
        const recommended = cost <= left
        if (recommended) left -= cost
        return { ...f, lineCost: cost, recommended }
      })
      return rows
    })

    const ranked = recommendations
    const recommendedSet = computed(
      () => new Set(recommendations.value.filter((r) => r.recommended).map((r) => r.item_sku))
    )

    const selectedRows = computed(() => ranked.value.filter((r) => selectedSkus.value.includes(r.item_sku)))
    const plannedSpend = computed(() => selectedRows.value.reduce((sum, r) => sum + r.lineCost, 0))
    const remaining = computed(() => budget.value - plannedSpend.value)

    const isSelected = (sku) => selectedSkus.value.includes(sku)
    // An unselected item that would exceed the remaining budget cannot be ticked
    const isDisabled = (row) => !isSelected(row.item_sku) && row.lineCost > remaining.value + 1e-6

    const toggle = (sku) => {
      selectedSkus.value = isSelected(sku)
        ? selectedSkus.value.filter((s) => s !== sku)
        : [...selectedSkus.value, sku]
    }

    // Whenever the budget (or data) changes, recommendations recompute and the
    // selection is reset to exactly the recommended set, discarding manual edits.
    watch(
      recommendations,
      (rows) => {
        selectedSkus.value = rows.filter((r) => r.recommended).map((r) => r.item_sku)
      },
      { immediate: true }
    )

    const loadForecasts = async () => {
      try {
        loading.value = true
        error.value = null
        forecasts.value = await api.getDemandForecasts()
        // Clamp default budget to slider max
        budget.value = Math.min(budget.value, maxBudget.value)
      } catch (err) {
        error.value = 'Failed to load demand forecasts: ' + err.message
      } finally {
        loading.value = false
      }
    }

    const placeOrder = async () => {
      if (selectedSkus.value.length === 0 || submitting.value) return
      submitting.value = true
      orderResult.value = null
      orderError.value = null
      try {
        const payload = {
          budget: budget.value,
          items: selectedRows.value.map((r) => ({ item_sku: r.item_sku, quantity: r.forecasted_demand }))
        }
        orderResult.value = await api.createRestockingOrder(payload)
      } catch (err) {
        // Backend returns a 400 with a human-readable `detail` on validation failure
        orderError.value = err?.response?.data?.detail || err.message
      } finally {
        submitting.value = false
      }
    }

    onMounted(loadForecasts)

    return {
      t,
      loading,
      error,
      budget,
      maxBudget,
      ranked,
      recommendedSet,
      selectedSkus,
      plannedSpend,
      remaining,
      submitting,
      orderResult,
      orderError,
      formatMoney,
      formatMoneyDecimals,
      isSelected,
      isDisabled,
      toggle,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-card {
  padding: 1.5rem;
  margin-bottom: 1.5rem;
}

.budget-label {
  display: block;
  font-size: 0.875rem;
  font-weight: 600;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-bottom: 0.75rem;
}

.budget-row {
  display: flex;
  align-items: center;
  gap: 1.5rem;
}

.budget-slider {
  flex: 1;
  accent-color: #0f172a;
}

.budget-value {
  min-width: 120px;
  text-align: right;
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
}

.hint {
  font-size: 0.813rem;
  color: #64748b;
  margin: 0.25rem 0 0;
}

.order-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}

.place-order-btn {
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  padding: 0.625rem 1.25rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.875rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.5rem;
  font-size: 0.875rem;
}

.banner-success {
  background: #d1fae5;
  border: 1px solid #a7f3d0;
  color: #065f46;
}

.banner-error {
  background: #fee2e2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

.banner-link {
  font-weight: 600;
  color: inherit;
  text-decoration: underline;
}

.row-selected {
  background: #f8fafc;
}

.recommended-tag {
  margin-left: 0.5rem;
}
</style>
